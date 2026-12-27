import 'package:material_ui/material_ui.dart';

/// Shown for the instant it takes to read the stored session at startup.
class SplashScreen extends StatelessWidget {
  const SplashScreen({super.key});

  @override
  Widget build(BuildContext context) =>
      const Scaffold(body: Center(child: CircularProgressIndicator()));
}
