import 'package:material_ui/material_ui.dart';

import '../../../l10n/app_localizations.dart';
import '../../../shell/placeholder_view.dart';

/// Library tab (M2.6: cover grid, Listening / Not started / Finished, search, filters).
class LibraryScreen extends StatelessWidget {
  const LibraryScreen({super.key});

  @override
  Widget build(BuildContext context) {
    final l10n = AppLocalizations.of(context);
    return Scaffold(
      appBar: AppBar(title: Text(l10n.tabLibrary)),
      body: PlaceholderView(
        icon: Icons.auto_stories_outlined,
        title: l10n.libraryEmpty,
        body: l10n.libraryComingSoon,
      ),
    );
  }
}
