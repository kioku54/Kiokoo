/// Route paths. Later milestones add e.g. `/library/book/:id` (M2.6), `/upload` (M2.2),
/// `/processing/:bookId` (M2.3), `/player/:bookId` (M2.4).
abstract final class Routes {
  static const splash = '/splash';
  static const login = '/login';
  static const library = '/library';
  static const processing = '/processing';
  static const settings = '/settings';

  /// Query parameter on [login] holding the location to return to after signing in.
  static const fromParam = 'from';
}
