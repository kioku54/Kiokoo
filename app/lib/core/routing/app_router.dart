import 'package:flutter/foundation.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';

import '../../features/auth/application/auth_controller.dart';
import '../../features/auth/presentation/login_screen.dart';
import '../../features/auth/presentation/splash_screen.dart';
import '../../features/library/presentation/library_screen.dart';
import '../../features/processing/presentation/processing_screen.dart';
import '../../features/settings/presentation/settings_screen.dart';
import '../../shell/home_shell.dart';
import 'routes.dart';

/// Where to send the user for [location] given the session: logged out → login (keeping the
/// target, e.g. a notification deep link, in `?from=`), logged in → away from login.
/// Pure, so it is unit-tested directly.
String? authRedirect(AuthState auth, Uri location) {
  final path = location.path;
  final atGate = path == Routes.login || path == Routes.splash;
  // Where the user actually wants to go.
  final wanted = atGate ? _from(location) : location;
  return switch (auth) {
    AuthUnknown() => path == Routes.splash ? null : _withFrom(Routes.splash, wanted),
    SignedOut() => path == Routes.login ? null : _withFrom(Routes.login, wanted),
    SignedIn() => atGate ? (wanted?.toString() ?? Routes.library) : null,
  };
}

Uri? _from(Uri location) {
  final from = location.queryParameters[Routes.fromParam];
  if (from == null) return null;
  final uri = Uri.tryParse(from);
  // Only in-app paths: never redirect to another host or back to a gate.
  if (uri == null || uri.hasScheme || uri.hasAuthority || !uri.path.startsWith('/')) return null;
  if (uri.path == Routes.login || uri.path == Routes.splash) return null;
  return uri;
}

String _withFrom(String target, Uri? wanted) {
  if (wanted == null || wanted.path == '/' || wanted.path == Routes.library) return target;
  return Uri(path: target, queryParameters: {Routes.fromParam: wanted.toString()}).toString();
}

final routerProvider = Provider<GoRouter>((ref) {
  final auth = ValueNotifier<AuthState>(ref.read(authControllerProvider));
  ref.listen(authControllerProvider, (_, next) => auth.value = next);

  final router = GoRouter(
    initialLocation: Routes.library,
    refreshListenable: auth,
    redirect: (context, state) => authRedirect(auth.value, state.uri),
    routes: [
      GoRoute(path: '/', redirect: (_, _) => Routes.library),
      GoRoute(path: Routes.splash, builder: (_, _) => const SplashScreen()),
      GoRoute(path: Routes.login, builder: (_, _) => const LoginScreen()),
      StatefulShellRoute.indexedStack(
        builder: (context, state, shell) => HomeShell(shell: shell),
        branches: [
          StatefulShellBranch(
            routes: [GoRoute(path: Routes.library, builder: (_, _) => const LibraryScreen())],
          ),
          StatefulShellBranch(
            routes: [GoRoute(path: Routes.processing, builder: (_, _) => const ProcessingScreen())],
          ),
          StatefulShellBranch(
            routes: [GoRoute(path: Routes.settings, builder: (_, _) => const SettingsScreen())],
          ),
        ],
      ),
    ],
  );
  ref.onDispose(() {
    router.dispose();
    auth.dispose();
  });
  return router;
});
