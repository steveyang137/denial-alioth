import 'dart:async';

import 'package:flutter_test/flutter_test.dart';

import '../lib/x55_status.dart';

const good = 'X55v1 1 82000 no-sim searching lte -78\n';

Future<void> stop(
  WidgetTester tester,
  StreamSubscription<X55Sample?> subscription,
) async {
  // StreamController cancels synchronously. Let the fake clock cross two
  // poll intervals. Flutter also checks for outstanding timers at teardown.
  unawaited(subscription.cancel());
  await tester.pump(const Duration(seconds: 2));
}

void main() {
  test('Linux uptime and boot-clock lifetime include the exact cutoff', () {
    expect(x55BootMs('82.49 392.71\n'), 82490);
    expect(x55BootMs('0.01 0.00\n'), 10);
    expect(() => x55BootMs('-82.40 392.00\n'), throwsFormatException);
    expect(() => x55BootMs('82.40\n'), throwsFormatException);
    expect(parseX55(good, 81999), isNull);
    expect(parseX55(good, 82000)?.level, 4);
    expect(parseX55(good, 93999)?.receipt, 'alioth-x55-drawn-1-82000-4');
    expect(parseX55(good, 94000), isNull);
    expect(parseX55(good, 1000000), isNull);
    expect(
      parseX55('X55v1 2 83000 no-sim not_registered lte -104\n', 83000)?.level,
      2,
    );
  });

  test(
    'only the exact ASCII line and allowed measurement range are usable',
    () {
      for (final raw in [
        '',
        good.trimRight(),
        ' $good',
        '$good\n',
        '$good$good',
        '$good\u0000',
        good.replaceAll('\n', '\r\n'),
        good.replaceFirst(' ', '  '),
        good.replaceFirst(' ', '\t'),
        good.replaceFirst(' ', '\u00a0'),
        for (final value in ['0', '01', '3', '１'])
          good.replaceFirst(' 1 ', ' $value '),
        for (final value in ['-1', '082000', '1.0', '9' * 32])
          good.replaceFirst('82000', value),
        for (final value in ['-141', '-43', '0', '-078', '-1e2', '-78.0'])
          good.replaceFirst('-78', value),
        good.replaceFirst('X55v1', 'X55v2'),
        good.replaceFirst('no-sim', 'sim'),
        good.replaceFirst('searching', 'registered'),
        good.replaceFirst('lte', 'nr5g'),
      ]) {
        expect(parseX55(raw, 82000), isNull, reason: raw);
      }
    },
  );

  test('K40 thresholds count lit bars without claiming registration', () {
    for (final pair in {
      -140: 0,
      -116: 0,
      -115: 1,
      -106: 1,
      -105: 2,
      -96: 2,
      -95: 3,
      -86: 3,
      -85: 4,
      -44: 4,
    }.entries) {
      final value = parseX55(good.replaceFirst('-78', '${pair.key}'), 82000)!;
      expect(value.level, pair.value);
      expect(value.label(true), contains('无 SIM 卡，未注册'));
      expect(value.label(false), contains('No SIM, not registered'));
    }
  });

  testWidgets('ordinary boot checks its marker once and never polls', (
    tester,
  ) async {
    var checks = 0;
    final events = <X55Sample?>[];
    final subscription = x55Status(
      enabled: () async {
        checks++;
        return false;
      },
      read: () async => fail('ordinary boot must not read a sample'),
      now: () => fail('ordinary boot must not read uptime'),
      acknowledge: (_) => fail('unexpected receipt'),
      onFirst: () => fail('unexpected wake'),
    ).listen(events.add);
    await tester.pump(const Duration(hours: 1));
    expect(events, [null]);
    expect(checks, 1);
    await stop(tester, subscription);
  });

  testWidgets('a blocked read cannot extend a previous measurement', (
    tester,
  ) async {
    final pending = Completer<String>();
    final events = <X55Sample?>[];
    var reads = 0;
    final subscription = x55Status(
      enabled: () async => true,
      read: () async => ++reads == 1 ? good : pending.future,
      now: () => 92500,
      acknowledge: (_) => fail('no painting'),
    ).listen(events.add);
    await tester.pump();
    expect(events.single!.reading.level, 4);
    await tester.pump(const Duration(milliseconds: 1499));
    expect(reads, 2);
    expect(events.length, 1);
    await tester.pump(const Duration(milliseconds: 1));
    expect(events.last, isNull);
    pending.complete(good);
    await tester.pump();
    expect(events.length, 2);
    await stop(tester, subscription);
    expect(reads, 2);
    expect(events.length, 2);
  });

  testWidgets('a late result cannot outlive its subscriber or wake it', (
    tester,
  ) async {
    final pending = Completer<String>();
    final subscription = x55Status(
      enabled: () async => true,
      read: () => pending.future,
      now: () => fail('subscriber has gone'),
      acknowledge: (_) => fail('no painting'),
      onFirst: () => fail('no wake after disposal'),
    ).listen((_) => fail('no late events'));
    await tester.pump();
    await stop(tester, subscription);
    pending.complete(good);
    await tester.pump(const Duration(seconds: 2));
  });

  testWidgets('a delayed read checks boottime on completion', (tester) async {
    var now = 82000;
    final pending = Completer<String>();
    final events = <X55Sample?>[];
    final subscription = x55Status(
      enabled: () async => true,
      read: () => pending.future,
      now: () => now,
      acknowledge: (_) => fail('no painting'),
      onFirst: () => fail('expired sample cannot wake'),
    ).listen(events.add);
    await tester.pump();
    now = 94000;
    pending.complete(good);
    await tester.pump();
    expect(events.whereType<X55Sample>(), isEmpty);
    await stop(tester, subscription);
  });
}
