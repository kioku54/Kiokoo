import 'package:material_ui/material_ui.dart';

import '../../../l10n/app_localizations.dart';
import '../../../shell/placeholder_view.dart';

/// Processing tab (M2.3: cards per book with stage, progress, ETAs and actions, A§9.1).
class ProcessingScreen extends StatelessWidget {
  const ProcessingScreen({super.key});

  @override
  Widget build(BuildContext context) {
    final l10n = AppLocalizations.of(context);
    return Scaffold(
      appBar: AppBar(title: Text(l10n.tabProcessing)),
      body: PlaceholderView(
        icon: Icons.hourglass_empty,
        title: l10n.processingEmpty,
        body: l10n.processingComingSoon,
      ),
    );
  }
}
