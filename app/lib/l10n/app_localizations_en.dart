// ignore: unused_import
import 'package:intl/intl.dart' as intl;

import 'app_localizations.dart';

// ignore_for_file: type=lint

/// The translations for English (`en`).
class AppLocalizationsEn extends AppLocalizations {
  AppLocalizationsEn([String locale = 'en']) : super(locale);

  @override
  String get appTitle => 'Kioku';

  @override
  String get loginTitle => 'Sign in';

  @override
  String get loginSubtitle => 'Your audiobook library';

  @override
  String get usernameLabel => 'Username';

  @override
  String get passwordLabel => 'Password';

  @override
  String get showPassword => 'Show password';

  @override
  String get hidePassword => 'Hide password';

  @override
  String get loginButton => 'Sign in';

  @override
  String get usernameRequired => 'Enter your username';

  @override
  String get passwordRequired => 'Enter your password';

  @override
  String get useTotpButton => 'Two-step verification enabled? Enter a code';

  @override
  String get totpTitle => 'Two-step verification';

  @override
  String get totpHelp => 'Enter the 6-digit code from your authenticator app.';

  @override
  String get totpLabel => 'Verification code';

  @override
  String get totpInvalidFormat => 'The code has 6 digits';

  @override
  String get verifyButton => 'Verify';

  @override
  String get backButton => 'Back';

  @override
  String get errorInvalidCredentials =>
      'Wrong username or password. If two-step verification is on, enter the code as well.';

  @override
  String get errorInvalidTotp => 'Wrong verification code or password.';

  @override
  String errorRateLimited(String duration) {
    return 'Too many sign-in attempts. Try again in $duration.';
  }

  @override
  String get errorRateLimitedUnknown =>
      'Too many sign-in attempts. Please try again in a few minutes.';

  @override
  String get errorNetwork => 'Can\'t reach the server. Check your connection and try again.';

  @override
  String errorServer(String status) {
    return 'The server had a problem ($status). Please try again later.';
  }

  @override
  String durationSeconds(int count) {
    String _temp0 = intl.Intl.pluralLogic(
      count,
      locale: localeName,
      other: '$count seconds',
      one: '1 second',
    );
    return '$_temp0';
  }

  @override
  String durationMinutes(int count) {
    String _temp0 = intl.Intl.pluralLogic(
      count,
      locale: localeName,
      other: '$count minutes',
      one: '1 minute',
    );
    return '$_temp0';
  }

  @override
  String get sessionExpired => 'Your session has expired. Please sign in again.';

  @override
  String get tabLibrary => 'Library';

  @override
  String get tabProcessing => 'Processing';

  @override
  String get tabSettings => 'Settings';

  @override
  String get libraryEmpty => 'Your library is empty';

  @override
  String get libraryComingSoon => 'Cover grid, search and filters arrive in a later version.';

  @override
  String get processingEmpty => 'No books are being processed';

  @override
  String get processingComingSoon => 'Processing progress, ETAs and actions will appear here.';

  @override
  String get settingsAccount => 'Account';

  @override
  String get settingsServer => 'Server';

  @override
  String get settingsVersion => 'Version';

  @override
  String get logout => 'Sign out';

  @override
  String get logoutConfirmTitle => 'Sign out of this device?';

  @override
  String get logoutConfirmBody => 'Downloaded books stay on this device. Sign in again to sync.';

  @override
  String get cancel => 'Cancel';

  @override
  String get loading => 'Loading…';
}
