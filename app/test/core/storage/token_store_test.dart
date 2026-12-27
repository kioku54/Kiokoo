import 'package:flutter_test/flutter_test.dart';
import 'package:kioku/core/storage/install_id.dart';
import 'package:kioku/core/storage/secure_store.dart';
import 'package:kioku/core/storage/token_store.dart';

AuthTokens _tokens(String gen) => AuthTokens(
  deviceId: 'd',
  accessToken: 'a$gen',
  refreshToken: 'r$gen',
  accessExpiresAt: DateTime.utc(2030),
  refreshExpiresAt: DateTime.utc(2031),
);

void main() {
  group('TokenStore', () {
    test('round-trips through storage as one JSON value', () async {
      final kv = InMemoryKeyValueStore();
      await TokenStore(kv).write(_tokens('1'));
      expect(kv.values.keys, [TokenStore.storageKey]);
      final read = await TokenStore(kv).read();
      expect(read!.accessToken, 'a1');
      expect(read.refreshToken, 'r1');
      expect(read.refreshExpiresAt, DateTime.utc(2031));
    });

    test('corrupt stored value reads as logged out', () async {
      final kv = InMemoryKeyValueStore({TokenStore.storageKey: '{not json'});
      expect(await TokenStore(kv).read(), isNull);
    });

    test('replace is a compare-and-set on the refresh token', () async {
      final store = TokenStore(InMemoryKeyValueStore());
      await store.write(_tokens('1'));
      expect(await store.replace(expected: _tokens('0'), next: _tokens('2')), isFalse);
      expect((await store.read())!.accessToken, 'a1');
      expect(await store.replace(expected: _tokens('1'), next: _tokens('2')), isTrue);
      expect((await store.read())!.accessToken, 'a2');
    });

    test('replace after clear does nothing', () async {
      final store = TokenStore(InMemoryKeyValueStore());
      await store.write(_tokens('1'));
      await store.clear();
      expect(await store.replace(expected: _tokens('1'), next: _tokens('2')), isFalse);
      expect(await store.read(), isNull);
    });

    test('writes persist in call order', () async {
      final kv = InMemoryKeyValueStore();
      final store = TokenStore(kv);
      final a = store.write(_tokens('1'));
      final b = store.clear();
      final c = store.write(_tokens('3'));
      await Future.wait([a, b, c]);
      expect((await TokenStore(kv).read())!.accessToken, 'a3');
    });

    test('toString never contains tokens', () {
      expect(_tokens('1').toString(), isNot(contains('a1')));
      expect(_tokens('1').toString(), isNot(contains('r1')));
    });
  });

  group('InstallIdStore', () {
    test('is created once and then stable', () async {
      final kv = InMemoryKeyValueStore();
      var n = 0;
      final first = await InstallIdStore(kv, generate: () => 'id-${n++}').get();
      final second = await InstallIdStore(kv, generate: () => 'id-${n++}').get();
      expect(first, 'id-0');
      expect(second, 'id-0');
    });
  });
}
