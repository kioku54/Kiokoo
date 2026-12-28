import 'package:uuid/uuid.dart';

import 'secure_store.dart';

/// A random id created on first launch and kept for the life of the installation.
///
/// Sent as `install_id` with every login: the backend then reuses this installation's device
/// (same `device_id`) instead of adding a new one per login. Also names the device and can tag
/// local data.
/// Note: on iOS the Keychain can survive an uninstall, so a reinstall may keep the id.
class InstallIdStore {
  InstallIdStore(this._kv, {String Function()? generate})
    : _generate = generate ?? (() => const Uuid().v4());

  static const storageKey = 'kioku.install_id';

  final SecureKeyValueStore _kv;
  final String Function() _generate;
  Future<String>? _value;

  Future<String> get() => _value ??= _load();

  Future<String> _load() async {
    final existing = await _kv.read(storageKey);
    if (existing != null && existing.isNotEmpty) return existing;
    final id = _generate();
    await _kv.write(storageKey, id);
    return id;
  }
}
