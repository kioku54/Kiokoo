import 'dart:async';

import 'package:flutter/services.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:material_ui/material_ui.dart';

import '../../../l10n/app_localizations.dart';
import '../application/auth_controller.dart';
import '../application/login_controller.dart';

/// Login (D-8): username + password, then a TOTP step when the account needs it.
class LoginScreen extends ConsumerStatefulWidget {
  const LoginScreen({super.key});

  @override
  ConsumerState<LoginScreen> createState() => _LoginScreenState();
}

class _LoginScreenState extends ConsumerState<LoginScreen> {
  final _credentialsForm = GlobalKey<FormState>();
  final _totpForm = GlobalKey<FormState>();
  final _username = TextEditingController();
  final _password = TextEditingController();
  final _totp = TextEditingController();
  bool _obscure = true;
  Timer? _unblock;

  @override
  void dispose() {
    _unblock?.cancel();
    _username.dispose();
    _password.dispose();
    _totp.dispose();
    super.dispose();
  }

  LoginController get _controller => ref.read(loginControllerProvider.notifier);

  void _submitCredentials() {
    if (!(_credentialsForm.currentState?.validate() ?? false)) return;
    TextInput.finishAutofillContext();
    unawaited(_controller.submitCredentials(_username.text, _password.text));
  }

  void _useTotp() {
    if (!(_credentialsForm.currentState?.validate() ?? false)) return;
    _controller.useTotp(_username.text, _password.text);
  }

  void _submitTotp() {
    if (!(_totpForm.currentState?.validate() ?? false)) return;
    unawaited(_controller.submitTotp(_totp.text));
  }

  /// Rebuild when a rate-limit block ends so the button comes back.
  void _scheduleUnblock(DateTime? until) {
    _unblock?.cancel();
    if (until == null) return;
    final wait = until.difference(ref.read(clockProvider)());
    if (wait.isNegative) return;
    _unblock = Timer(wait, () {
      if (mounted) setState(() {});
    });
  }

  @override
  Widget build(BuildContext context) {
    ref.listen(loginControllerProvider.select((s) => s.blockedUntil), (_, until) {
      _scheduleUnblock(until);
    });
    final state = ref.watch(loginControllerProvider);
    final auth = ref.watch(authControllerProvider);
    final l10n = AppLocalizations.of(context);
    final theme = Theme.of(context);
    final blocked = _controller.isBlocked;
    final expired = auth is SignedOut && auth.reason == SignOutReason.expired;

    return Scaffold(
      body: SafeArea(
        child: Center(
          child: SingleChildScrollView(
            padding: const EdgeInsets.all(24),
            child: ConstrainedBox(
              constraints: const BoxConstraints(maxWidth: 420),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: [
                  Icon(Icons.headphones_rounded, size: 56, color: theme.colorScheme.primary),
                  const SizedBox(height: 12),
                  Text(
                    l10n.appTitle,
                    textAlign: TextAlign.center,
                    style: theme.textTheme.headlineMedium,
                  ),
                  Text(
                    l10n.loginSubtitle,
                    textAlign: TextAlign.center,
                    style: theme.textTheme.bodyMedium?.copyWith(
                      color: theme.colorScheme.onSurfaceVariant,
                    ),
                  ),
                  const SizedBox(height: 32),
                  if (expired && state.error == null) ...[
                    _Notice(text: l10n.sessionExpired, error: false),
                    const SizedBox(height: 16),
                  ],
                  if (state.error case final error?) ...[
                    _Notice(text: _errorText(l10n, error), error: true),
                    const SizedBox(height: 16),
                  ],
                  AnimatedSwitcher(
                    duration: const Duration(milliseconds: 200),
                    child: switch (state.step) {
                      LoginStep.credentials => _credentials(l10n, state, blocked),
                      LoginStep.totp => _totpStep(l10n, theme, state, blocked),
                    },
                  ),
                ],
              ),
            ),
          ),
        ),
      ),
    );
  }

  Widget _credentials(AppLocalizations l10n, LoginState state, bool blocked) {
    final enabled = !state.submitting;
    return Form(
      key: _credentialsForm,
      child: AutofillGroup(
        child: Column(
          key: const ValueKey('credentials'),
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Text(l10n.loginTitle, style: Theme.of(context).textTheme.titleLarge),
            const SizedBox(height: 16),
            TextFormField(
              key: const Key('login.username'),
              controller: _username,
              enabled: enabled,
              autofillHints: const [AutofillHints.username],
              autocorrect: false,
              textInputAction: TextInputAction.next,
              decoration: InputDecoration(
                labelText: l10n.usernameLabel,
                prefixIcon: const Icon(Icons.person_outline),
              ),
              validator: (v) => (v == null || v.trim().isEmpty) ? l10n.usernameRequired : null,
            ),
            const SizedBox(height: 16),
            TextFormField(
              key: const Key('login.password'),
              controller: _password,
              enabled: enabled,
              obscureText: _obscure,
              autofillHints: const [AutofillHints.password],
              textInputAction: TextInputAction.done,
              onFieldSubmitted: (_) => blocked ? null : _submitCredentials(),
              decoration: InputDecoration(
                labelText: l10n.passwordLabel,
                prefixIcon: const Icon(Icons.lock_outline),
                suffixIcon: IconButton(
                  tooltip: _obscure ? l10n.showPassword : l10n.hidePassword,
                  icon: Icon(_obscure ? Icons.visibility_outlined : Icons.visibility_off_outlined),
                  onPressed: () => setState(() => _obscure = !_obscure),
                ),
              ),
              validator: (v) => (v == null || v.isEmpty) ? l10n.passwordRequired : null,
            ),
            const SizedBox(height: 24),
            FilledButton(
              key: const Key('login.submit'),
              onPressed: enabled && !blocked ? _submitCredentials : null,
              child: state.submitting ? const _ButtonSpinner() : Text(l10n.loginButton),
            ),
            const SizedBox(height: 8),
            TextButton(
              key: const Key('login.useTotp'),
              onPressed: enabled && !blocked ? _useTotp : null,
              child: Text(l10n.useTotpButton, textAlign: TextAlign.center),
            ),
          ],
        ),
      ),
    );
  }

  Widget _totpStep(AppLocalizations l10n, ThemeData theme, LoginState state, bool blocked) {
    final enabled = !state.submitting;
    return Form(
      key: _totpForm,
      child: Column(
        key: const ValueKey('totp'),
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          Text(l10n.totpTitle, style: theme.textTheme.titleLarge),
          const SizedBox(height: 8),
          Text(l10n.totpHelp, style: theme.textTheme.bodyMedium),
          const SizedBox(height: 16),
          TextFormField(
            key: const Key('login.totp'),
            controller: _totp,
            enabled: enabled,
            autofocus: true,
            keyboardType: TextInputType.number,
            autofillHints: const [AutofillHints.oneTimeCode],
            inputFormatters: [
              FilteringTextInputFormatter.digitsOnly,
              LengthLimitingTextInputFormatter(6),
            ],
            textInputAction: TextInputAction.done,
            onFieldSubmitted: (_) => blocked ? null : _submitTotp(),
            style: theme.textTheme.headlineSmall?.copyWith(letterSpacing: 8),
            textAlign: TextAlign.center,
            decoration: InputDecoration(labelText: l10n.totpLabel),
            validator: (v) =>
                (v == null || !RegExp(r'^\d{6}$').hasMatch(v)) ? l10n.totpInvalidFormat : null,
          ),
          const SizedBox(height: 24),
          FilledButton(
            key: const Key('login.verify'),
            onPressed: enabled && !blocked ? _submitTotp : null,
            child: state.submitting ? const _ButtonSpinner() : Text(l10n.verifyButton),
          ),
          const SizedBox(height: 8),
          TextButton(
            key: const Key('login.back'),
            onPressed: enabled
                ? () {
                    _totp.clear();
                    _controller.back();
                  }
                : null,
            child: Text(l10n.backButton),
          ),
        ],
      ),
    );
  }

  static String _errorText(AppLocalizations l10n, LoginError error) => switch (error) {
    InvalidCredentials() => l10n.errorInvalidCredentials,
    InvalidTotp() => l10n.errorInvalidTotp,
    RateLimited(retryAfter: final after?) => l10n.errorRateLimited(formatWait(l10n, after)),
    RateLimited() => l10n.errorRateLimitedUnknown,
    NetworkError() => l10n.errorNetwork,
    ServerError(:final status) => l10n.errorServer(status?.toString() ?? '?'),
  };
}

/// "45 giây" under a minute, otherwise whole minutes rounded up ("15 phút").
String formatWait(AppLocalizations l10n, Duration d) {
  if (d.inSeconds < 60) return l10n.durationSeconds(d.inSeconds < 1 ? 1 : d.inSeconds);
  return l10n.durationMinutes((d.inSeconds / 60).ceil());
}

class _Notice extends StatelessWidget {
  const _Notice({required this.text, required this.error});

  final String text;
  final bool error;

  @override
  Widget build(BuildContext context) {
    final scheme = Theme.of(context).colorScheme;
    final bg = error ? scheme.errorContainer : scheme.secondaryContainer;
    final fg = error ? scheme.onErrorContainer : scheme.onSecondaryContainer;
    return Semantics(
      liveRegion: true,
      child: Container(
        key: Key(error ? 'login.error' : 'login.notice'),
        padding: const EdgeInsets.all(12),
        decoration: BoxDecoration(color: bg, borderRadius: BorderRadius.circular(12)),
        child: Row(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Icon(error ? Icons.error_outline : Icons.info_outline, color: fg),
            const SizedBox(width: 12),
            Expanded(
              child: Text(text, style: TextStyle(color: fg)),
            ),
          ],
        ),
      ),
    );
  }
}

class _ButtonSpinner extends StatelessWidget {
  const _ButtonSpinner();

  @override
  Widget build(BuildContext context) =>
      const SizedBox.square(dimension: 20, child: CircularProgressIndicator(strokeWidth: 2));
}
