import 'dart:async';

import 'package:flutter/foundation.dart';
import 'package:flutter/widgets.dart';
import 'package:flutter_localizations/flutter_localizations.dart';
import 'package:intl/intl.dart' as intl;

import 'app_localizations_en.dart';
import 'app_localizations_vi.dart';

// ignore_for_file: type=lint

/// Callers can lookup localized strings with an instance of AppLocalizations
/// returned by `AppLocalizations.of(context)`.
///
/// Applications need to include `AppLocalizations.delegate()` in their app's
/// `localizationDelegates` list, and the locales they support in the app's
/// `supportedLocales` list. For example:
///
/// ```dart
/// import 'l10n/app_localizations.dart';
///
/// return MaterialApp(
///   localizationsDelegates: AppLocalizations.localizationsDelegates,
///   supportedLocales: AppLocalizations.supportedLocales,
///   home: MyApplicationHome(),
/// );
/// ```
///
/// ## Update pubspec.yaml
///
/// Please make sure to update your pubspec.yaml to include the following
/// packages:
///
/// ```yaml
/// dependencies:
///   # Internationalization support.
///   flutter_localizations:
///     sdk: flutter
///   intl: any # Use the pinned version from flutter_localizations
///
///   # Rest of dependencies
/// ```
///
/// ## iOS Applications
///
/// iOS applications define key application metadata, including supported
/// locales, in an Info.plist file that is built into the application bundle.
/// To configure the locales supported by your app, you’ll need to edit this
/// file.
///
/// First, open your project’s ios/Runner.xcworkspace Xcode workspace file.
/// Then, in the Project Navigator, open the Info.plist file under the Runner
/// project’s Runner folder.
///
/// Next, select the Information Property List item, select Add Item from the
/// Editor menu, then select Localizations from the pop-up menu.
///
/// Select and expand the newly-created Localizations item then, for each
/// locale your application supports, add a new item and select the locale
/// you wish to add from the pop-up menu in the Value field. This list should
/// be consistent with the languages listed in the AppLocalizations.supportedLocales
/// property.
abstract class AppLocalizations {
  AppLocalizations(String locale) : localeName = intl.Intl.canonicalizedLocale(locale.toString());

  final String localeName;

  static AppLocalizations of(BuildContext context) {
    return Localizations.of<AppLocalizations>(context, AppLocalizations)!;
  }

  static const LocalizationsDelegate<AppLocalizations> delegate = _AppLocalizationsDelegate();

  /// A list of this localizations delegate along with the default localizations
  /// delegates.
  ///
  /// Returns a list of localizations delegates containing this delegate along with
  /// GlobalMaterialLocalizations.delegate, GlobalCupertinoLocalizations.delegate,
  /// and GlobalWidgetsLocalizations.delegate.
  ///
  /// Additional delegates can be added by appending to this list in
  /// MaterialApp. This list does not have to be used at all if a custom list
  /// of delegates is preferred or required.
  static const List<LocalizationsDelegate<dynamic>> localizationsDelegates =
      <LocalizationsDelegate<dynamic>>[
        delegate,
        GlobalMaterialLocalizations.delegate,
        GlobalCupertinoLocalizations.delegate,
        GlobalWidgetsLocalizations.delegate,
      ];

  /// A list of this localizations delegate's supported locales.
  static const List<Locale> supportedLocales = <Locale>[Locale('en'), Locale('vi')];

  /// No description provided for @appTitle.
  ///
  /// In vi, this message translates to:
  /// **'Kioku'**
  String get appTitle;

  /// No description provided for @loginTitle.
  ///
  /// In vi, this message translates to:
  /// **'Đăng nhập'**
  String get loginTitle;

  /// No description provided for @loginSubtitle.
  ///
  /// In vi, this message translates to:
  /// **'Thư viện sách nói của bạn'**
  String get loginSubtitle;

  /// No description provided for @usernameLabel.
  ///
  /// In vi, this message translates to:
  /// **'Tên đăng nhập'**
  String get usernameLabel;

  /// No description provided for @passwordLabel.
  ///
  /// In vi, this message translates to:
  /// **'Mật khẩu'**
  String get passwordLabel;

  /// No description provided for @showPassword.
  ///
  /// In vi, this message translates to:
  /// **'Hiện mật khẩu'**
  String get showPassword;

  /// No description provided for @hidePassword.
  ///
  /// In vi, this message translates to:
  /// **'Ẩn mật khẩu'**
  String get hidePassword;

  /// No description provided for @loginButton.
  ///
  /// In vi, this message translates to:
  /// **'Đăng nhập'**
  String get loginButton;

  /// No description provided for @usernameRequired.
  ///
  /// In vi, this message translates to:
  /// **'Vui lòng nhập tên đăng nhập'**
  String get usernameRequired;

  /// No description provided for @passwordRequired.
  ///
  /// In vi, this message translates to:
  /// **'Vui lòng nhập mật khẩu'**
  String get passwordRequired;

  /// No description provided for @useTotpButton.
  ///
  /// In vi, this message translates to:
  /// **'Tài khoản có xác thực hai bước? Nhập mã'**
  String get useTotpButton;

  /// No description provided for @totpTitle.
  ///
  /// In vi, this message translates to:
  /// **'Xác thực hai bước'**
  String get totpTitle;

  /// No description provided for @totpHelp.
  ///
  /// In vi, this message translates to:
  /// **'Nhập mã 6 chữ số trong ứng dụng xác thực của bạn.'**
  String get totpHelp;

  /// No description provided for @totpLabel.
  ///
  /// In vi, this message translates to:
  /// **'Mã xác thực'**
  String get totpLabel;

  /// No description provided for @totpInvalidFormat.
  ///
  /// In vi, this message translates to:
  /// **'Mã gồm 6 chữ số'**
  String get totpInvalidFormat;

  /// No description provided for @verifyButton.
  ///
  /// In vi, this message translates to:
  /// **'Xác nhận'**
  String get verifyButton;

  /// No description provided for @backButton.
  ///
  /// In vi, this message translates to:
  /// **'Quay lại'**
  String get backButton;

  /// No description provided for @errorInvalidCredentials.
  ///
  /// In vi, this message translates to:
  /// **'Sai tên đăng nhập hoặc mật khẩu. Nếu tài khoản đã bật xác thực hai bước, hãy nhập cả mã xác thực.'**
  String get errorInvalidCredentials;

  /// No description provided for @errorInvalidTotp.
  ///
  /// In vi, this message translates to:
  /// **'Mã xác thực hoặc mật khẩu không đúng.'**
  String get errorInvalidTotp;

  /// No description provided for @errorRateLimited.
  ///
  /// In vi, this message translates to:
  /// **'Bạn đã thử đăng nhập quá nhiều lần. Thử lại sau {duration}.'**
  String errorRateLimited(String duration);

  /// No description provided for @errorRateLimitedUnknown.
  ///
  /// In vi, this message translates to:
  /// **'Bạn đã thử đăng nhập quá nhiều lần. Vui lòng thử lại sau ít phút.'**
  String get errorRateLimitedUnknown;

  /// No description provided for @errorNetwork.
  ///
  /// In vi, this message translates to:
  /// **'Không kết nối được máy chủ. Hãy kiểm tra mạng rồi thử lại.'**
  String get errorNetwork;

  /// No description provided for @errorServer.
  ///
  /// In vi, this message translates to:
  /// **'Máy chủ đang gặp lỗi ({status}). Vui lòng thử lại sau.'**
  String errorServer(String status);

  /// No description provided for @durationSeconds.
  ///
  /// In vi, this message translates to:
  /// **'{count} giây'**
  String durationSeconds(int count);

  /// No description provided for @durationMinutes.
  ///
  /// In vi, this message translates to:
  /// **'{count} phút'**
  String durationMinutes(int count);

  /// No description provided for @sessionExpired.
  ///
  /// In vi, this message translates to:
  /// **'Phiên đăng nhập đã hết hạn. Vui lòng đăng nhập lại.'**
  String get sessionExpired;

  /// No description provided for @tabLibrary.
  ///
  /// In vi, this message translates to:
  /// **'Thư viện'**
  String get tabLibrary;

  /// No description provided for @tabProcessing.
  ///
  /// In vi, this message translates to:
  /// **'Đang xử lý'**
  String get tabProcessing;

  /// No description provided for @tabSettings.
  ///
  /// In vi, this message translates to:
  /// **'Cài đặt'**
  String get tabSettings;

  /// No description provided for @libraryEmpty.
  ///
  /// In vi, this message translates to:
  /// **'Thư viện chưa có sách'**
  String get libraryEmpty;

  /// No description provided for @libraryComingSoon.
  ///
  /// In vi, this message translates to:
  /// **'Lưới bìa sách, tìm kiếm và bộ lọc sẽ có ở phiên bản sau.'**
  String get libraryComingSoon;

  /// No description provided for @processingEmpty.
  ///
  /// In vi, this message translates to:
  /// **'Không có sách nào đang xử lý'**
  String get processingEmpty;

  /// No description provided for @processingComingSoon.
  ///
  /// In vi, this message translates to:
  /// **'Tiến độ xử lý, thời gian dự kiến và thao tác sẽ hiển thị ở đây.'**
  String get processingComingSoon;

  /// No description provided for @settingsAccount.
  ///
  /// In vi, this message translates to:
  /// **'Tài khoản'**
  String get settingsAccount;

  /// No description provided for @settingsServer.
  ///
  /// In vi, this message translates to:
  /// **'Máy chủ'**
  String get settingsServer;

  /// No description provided for @settingsVersion.
  ///
  /// In vi, this message translates to:
  /// **'Phiên bản'**
  String get settingsVersion;

  /// No description provided for @logout.
  ///
  /// In vi, this message translates to:
  /// **'Đăng xuất'**
  String get logout;

  /// No description provided for @logoutConfirmTitle.
  ///
  /// In vi, this message translates to:
  /// **'Đăng xuất khỏi thiết bị này?'**
  String get logoutConfirmTitle;

  /// No description provided for @logoutConfirmBody.
  ///
  /// In vi, this message translates to:
  /// **'Sách đã tải về vẫn được giữ trên máy. Bạn cần đăng nhập lại để đồng bộ.'**
  String get logoutConfirmBody;

  /// No description provided for @cancel.
  ///
  /// In vi, this message translates to:
  /// **'Huỷ'**
  String get cancel;

  /// No description provided for @loading.
  ///
  /// In vi, this message translates to:
  /// **'Đang tải…'**
  String get loading;
}

class _AppLocalizationsDelegate extends LocalizationsDelegate<AppLocalizations> {
  const _AppLocalizationsDelegate();

  @override
  Future<AppLocalizations> load(Locale locale) {
    return SynchronousFuture<AppLocalizations>(lookupAppLocalizations(locale));
  }

  @override
  bool isSupported(Locale locale) => <String>['en', 'vi'].contains(locale.languageCode);

  @override
  bool shouldReload(_AppLocalizationsDelegate old) => false;
}

AppLocalizations lookupAppLocalizations(Locale locale) {
  // Lookup logic when only language code is specified.
  switch (locale.languageCode) {
    case 'en':
      return AppLocalizationsEn();
    case 'vi':
      return AppLocalizationsVi();
  }

  throw FlutterError(
    'AppLocalizations.delegate failed to load unsupported locale "$locale". This is likely '
    'an issue with the localizations generation tool. Please file an issue '
    'on GitHub with a reproducible sample app and the gen-l10n configuration '
    'that was used.',
  );
}
