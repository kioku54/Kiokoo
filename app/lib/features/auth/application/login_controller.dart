import 'dart:async';

import 'package:flutter/foundation.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../../core/api/api_exception.dart';
import 'auth_controller.dart';

enum LoginStep { credentials, totp }

/// What to tell the user after a failed attempt.
sealed class LoginError {
  const LoginError();
}

final class InvalidCredentials extends LoginError {
  const InvalidCredentials();
}

final class InvalidTotp extends LoginError {
  const InvalidTotp();
}

final class RateLimited extends LoginError {
  const RateLimited(this.retryAfter);

  /// Null when the server sent no usable `Retry-After`.
  final Duration? retryAfter;
}

final class NetworkError extends LoginError {
  const NetworkError();
}

final class ServerError extends LoginError {
  const ServerError(this.status);
  final int? status;
}

@immutable
class LoginState {
  const LoginState({
    this.step = LoginStep.credentials,
    this.submitting = false,
    this.error,
    this.blockedUntil,
  });

  final LoginStep step;
  final bool submitting;
  final LoginError? error;

  /// After a 429: no new attempt before this time.
  final DateTime? blockedUntil;

  LoginState copyWith({
    LoginStep? step,
    bool? submitting,
    LoginError? Function()? error,
    DateTime? Function()? blockedUntil,
  }) => LoginState(
    step: step ?? this.step,
    submitting: submitting ?? this.submitting,
    error: error != null ? error() : this.error,
    blockedUntil: blockedUntil != null ? blockedUntil() : this.blockedUntil,
  );
}

/// Clock for rate-limit timing; overridden in tests.
final clockProvider = Provider<DateTime Function()>((ref) => DateTime.now);

final loginControllerProvider = NotifierProvider.autoDispose<LoginController, LoginState>(
  LoginController.new,
);

/// The two-step login form (D-8).
///
/// The backend answers a wrong password and a missing/wrong TOTP code with the same 401
/// (`invalid_credentials`), and counts every failure against 5 attempts / 15 min / IP. So:
/// * once an account is known to use TOTP (a previous login with a code), the TOTP step is
///   shown right after the password, before any request;
/// * otherwise a 401 at the password step says "wrong password, or enter your code" and
///   offers the TOTP step;
/// * a future backend code `totp_required` (password right, code missing) goes straight to
///   the TOTP step without an error.
class LoginController extends Notifier<LoginState> {
  String _username = '';
  String _password = '';
  bool _totpExpected = false;

  @override
  LoginState build() {
    unawaited(
      ref.read(authRepositoryProvider).totpHint().then((hint) {
        if (ref.mounted) _totpExpected = hint;
      }, onError: (Object _) {}),
    );
    return const LoginState();
  }

  DateTime _now() => ref.read(clockProvider)();

  bool get isBlocked {
    final until = state.blockedUntil;
    return until != null && _now().isBefore(until);
  }

  Future<void> submitCredentials(String username, String password) async {
    _username = username.trim();
    _password = password;
    if (_totpExpected) {
      state = state.copyWith(step: LoginStep.totp, error: () => null);
      return;
    }
    await _attempt(null);
  }

  /// "I use two-step verification": go to the code step without a request.
  void useTotp(String username, String password) {
    _username = username.trim();
    _password = password;
    state = state.copyWith(step: LoginStep.totp, error: () => null);
  }

  Future<void> submitTotp(String code) => _attempt(code.trim());

  void back() {
    state = state.copyWith(step: LoginStep.credentials, error: () => null);
  }

  Future<void> _attempt(String? totp) async {
    if (state.submitting || isBlocked) return;
    state = state.copyWith(submitting: true, error: () => null);
    try {
      await ref
          .read(authControllerProvider.notifier)
          .login(username: _username, password: _password, totp: totp);
      if (ref.mounted) state = state.copyWith(submitting: false);
    } on ApiException catch (e) {
      if (!ref.mounted) return;
      if (e.kind == ApiFailureKind.unauthorized && e.code == 'totp_required') {
        _totpExpected = true;
        state = state.copyWith(submitting: false, step: LoginStep.totp);
        return;
      }
      state = state.copyWith(
        submitting: false,
        error: () => _errorFor(e, totp != null),
        blockedUntil: () => e.kind == ApiFailureKind.rateLimited
            ? _now().add(e.retryAfter ?? const Duration(minutes: 1))
            : null,
      );
    } on Object catch (e) {
      // Unexpected (e.g. secure storage failure): never leave the form spinning.
      debugPrint('login failed unexpectedly: ${e.runtimeType}');
      if (ref.mounted) {
        state = state.copyWith(submitting: false, error: () => const ServerError(null));
      }
    }
  }

  static LoginError _errorFor(ApiException e, bool withTotp) => switch (e.kind) {
    ApiFailureKind.unauthorized => withTotp ? const InvalidTotp() : const InvalidCredentials(),
    ApiFailureKind.rateLimited => RateLimited(e.retryAfter),
    ApiFailureKind.network || ApiFailureKind.cancelled => const NetworkError(),
    ApiFailureKind.server => ServerError(e.statusCode),
  };
}
