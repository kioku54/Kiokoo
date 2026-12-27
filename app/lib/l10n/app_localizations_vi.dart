// ignore: unused_import
import 'package:intl/intl.dart' as intl;

import 'app_localizations.dart';

// ignore_for_file: type=lint

/// The translations for Vietnamese (`vi`).
class AppLocalizationsVi extends AppLocalizations {
  AppLocalizationsVi([String locale = 'vi']) : super(locale);

  @override
  String get appTitle => 'Kioku';

  @override
  String get loginTitle => 'Đăng nhập';

  @override
  String get loginSubtitle => 'Thư viện sách nói của bạn';

  @override
  String get usernameLabel => 'Tên đăng nhập';

  @override
  String get passwordLabel => 'Mật khẩu';

  @override
  String get showPassword => 'Hiện mật khẩu';

  @override
  String get hidePassword => 'Ẩn mật khẩu';

  @override
  String get loginButton => 'Đăng nhập';

  @override
  String get usernameRequired => 'Vui lòng nhập tên đăng nhập';

  @override
  String get passwordRequired => 'Vui lòng nhập mật khẩu';

  @override
  String get useTotpButton => 'Tài khoản có xác thực hai bước? Nhập mã';

  @override
  String get totpTitle => 'Xác thực hai bước';

  @override
  String get totpHelp => 'Nhập mã 6 chữ số trong ứng dụng xác thực của bạn.';

  @override
  String get totpLabel => 'Mã xác thực';

  @override
  String get totpInvalidFormat => 'Mã gồm 6 chữ số';

  @override
  String get verifyButton => 'Xác nhận';

  @override
  String get backButton => 'Quay lại';

  @override
  String get errorInvalidCredentials =>
      'Sai tên đăng nhập hoặc mật khẩu. Nếu tài khoản đã bật xác thực hai bước, hãy nhập cả mã xác thực.';

  @override
  String get errorInvalidTotp => 'Mã xác thực hoặc mật khẩu không đúng.';

  @override
  String errorRateLimited(String duration) {
    return 'Bạn đã thử đăng nhập quá nhiều lần. Thử lại sau $duration.';
  }

  @override
  String get errorRateLimitedUnknown =>
      'Bạn đã thử đăng nhập quá nhiều lần. Vui lòng thử lại sau ít phút.';

  @override
  String get errorNetwork => 'Không kết nối được máy chủ. Hãy kiểm tra mạng rồi thử lại.';

  @override
  String errorServer(String status) {
    return 'Máy chủ đang gặp lỗi ($status). Vui lòng thử lại sau.';
  }

  @override
  String durationSeconds(int count) {
    return '$count giây';
  }

  @override
  String durationMinutes(int count) {
    return '$count phút';
  }

  @override
  String get sessionExpired => 'Phiên đăng nhập đã hết hạn. Vui lòng đăng nhập lại.';

  @override
  String get tabLibrary => 'Thư viện';

  @override
  String get tabProcessing => 'Đang xử lý';

  @override
  String get tabSettings => 'Cài đặt';

  @override
  String get libraryEmpty => 'Thư viện chưa có sách';

  @override
  String get libraryComingSoon => 'Lưới bìa sách, tìm kiếm và bộ lọc sẽ có ở phiên bản sau.';

  @override
  String get processingEmpty => 'Không có sách nào đang xử lý';

  @override
  String get processingComingSoon =>
      'Tiến độ xử lý, thời gian dự kiến và thao tác sẽ hiển thị ở đây.';

  @override
  String get settingsAccount => 'Tài khoản';

  @override
  String get settingsServer => 'Máy chủ';

  @override
  String get settingsVersion => 'Phiên bản';

  @override
  String get logout => 'Đăng xuất';

  @override
  String get logoutConfirmTitle => 'Đăng xuất khỏi thiết bị này?';

  @override
  String get logoutConfirmBody =>
      'Sách đã tải về vẫn được giữ trên máy. Bạn cần đăng nhập lại để đồng bộ.';

  @override
  String get cancel => 'Huỷ';

  @override
  String get loading => 'Đang tải…';
}
