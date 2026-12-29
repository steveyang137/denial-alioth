import 'dart:async';
import 'dart:ui' as ui;

import 'package:flutter/rendering.dart' show RenderRepaintBoundary;
import 'package:flutter/widgets.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';

import '../lib/fade_snapshot.dart';
import '../lib/glyphs.dart';
import '../lib/mobile_network_snapshot.dart';
import '../lib/x55_status.dart';

const first = 'X55v1 1 82000 no-sim searching lte -78\n';
const second = 'X55v1 2 83000 no-sim searching lte -78\n';
const lock = StatusIconCluster(battery: BatteryStatus());
const bar = StatusCluster(battery: BatteryStatus());

class Probe {
  bool trialBoot = true;
  String raw = first;
  int uptime = 82000;
  int starts = 0;
  int reads = 0;
  bool permitted = false;
  int wakeCount = 0;
  final wake = X55WakeOnce();
  final receipts = <String>[];
  Future<String> Function()? reader;

  Stream<X55Sample?> measurements() => x55Status(
    enabled: () async {
      starts++;
      return trialBoot;
    },
    read: () async {
      reads++;
      return reader == null ? raw : reader!();
    },
    now: () => uptime,
    acknowledge: (value) => receipts.add(value.receipt),
    onFirst: () => wake.decide(() => permitted, () {
      wakeCount++;
    }),
  );

  Widget app({
    Widget marks = bar,
    bool airplane = false,
    MobileNetworkSnapshot mobile = const MobileNetworkSnapshot(),
  }) => ProviderScope(
    overrides: [
      x55StatusProvider.overrideWith((_) => measurements()),
      mobileNetworkProvider.overrideWithValue(AsyncData(mobile)),
      airplaneModeProvider.overrideWithValue((enabled: airplane)),
    ],
    child: Directionality(
      textDirection: TextDirection.ltr,
      child: MediaQuery(
        data: const MediaQueryData(),
        child: Center(child: marks),
      ),
    ),
  );
}

Future<void> show(WidgetTester tester, Widget root) async {
  await tester.pumpWidget(root);
  await tester.pump();
  await tester.pump();
}

Future<void> remove(WidgetTester tester) async {
  await tester.pumpWidget(const SizedBox.shrink());
  await tester.pump();
}

SignalGlyph signal(WidgetTester tester) =>
    tester.widget<SignalGlyph>(find.byType(SignalGlyph));

const _rowKey = ValueKey('measured row');

// Sample the actual painter, including its badge and clear surround.
// A fixture with only a correct widget level but an all-dim painter must fail.
Future<void> verifyInk(
  WidgetTester tester,
  int level, {
  bool unavailable = false,
}) async {
  final boundary = tester.renderObject<RenderRepaintBoundary>(
    find.byKey(_rowKey),
  );
  final alpha = await tester.runAsync(() async {
    final image = await boundary.toImage(pixelRatio: 4);
    try {
      final pixels = (await image.toByteData(
        format: ui.ImageByteFormat.rawRgba,
      ))!;
      int sample(double x, double y) => pixels.getUint8(
        4 * ((4 * y).floor() * image.width + (4 * x).floor()) + 3,
      );
      return [
        for (var i = 0; i < 4; i++) sample(1.5 + 4.5 * i, 11),
        sample(2.5, 2.5),
        sample(1, 1),
        sample(4, 1),
        sample(2.5, 0.25),
        sample(2.5, 4.25),
      ];
    } finally {
      image.dispose();
    }
  });
  expect(alpha, isNotNull);
  for (var i = 0; i < 4; i++) {
    expect(alpha![i], i < level ? equals(255) : inInclusiveRange(75, 78));
  }
  expect(
    alpha!.skip(4),
    unavailable ? [255, 0, 0, 255, 255] : [255, 255, 255, 0, 0],
  );
}

void main() {
  testWidgets(
    'daily boot without a modem shows dim bars and unavailable, never no SIM',
    (tester) async {
      final probe = Probe()..trialBoot = false;
      await show(
        tester,
        probe.app(
          marks: const RepaintBoundary(key: _rowKey, child: bar),
        ),
      );
      expect(signal(tester).mark, CellularMark.unavailable);
      expect(signal(tester).active, isFalse);
      expect(signal(tester).x55, isNull);
      expect(find.bySemanticsLabel('Unavailable'), findsOneWidget);
      expect(
        find.bySemanticsLabel(RegExp('No SIM|Connected|LTE')),
        findsNothing,
      );
      await verifyInk(tester, 0, unavailable: true);
      await tester.pump(const Duration(minutes: 2));
      expect(probe.reads, 0);
      expect(probe.wakeCount, 0);
      expect(probe.receipts, isEmpty);
      await remove(tester);

      const absent = MobileNetworkSnapshot(
        simPresence: MobileSimPresence.absent,
      );
      await show(tester, probe.app(mobile: absent));
      expect(find.byType(SignalGlyph), findsNothing);
      await remove(tester);
    },
  );

  testWidgets(
    'bar, shade and lock share a single observation and crossed glyph',
    (tester) async {
      final probe = Probe();
      await show(
        tester,
        probe.app(marks: const Column(children: [bar, bar, lock])),
      );
      final marks = tester.widgetList<SignalGlyph>(find.byType(SignalGlyph));
      expect(marks.length, 3);
      for (final mark in marks) {
        expect(mark.mark, CellularMark.noService);
        expect(mark.active, isTrue);
        expect(mark.level, 4);
        expect(mark.x55, same(marks.first.x55));
      }
      expect(
        find.bySemanticsLabel(
          'No SIM, not registered, LTE signal 4 of 4, -78 dBm',
        ),
        findsNWidgets(3),
      );
      expect(find.text('4G'), findsNothing);
      expect(find.text('LTE'), findsNothing);
      expect(probe.starts, 1);
      expect(probe.receipts, ['alioth-x55-drawn-1-82000-4']);
      expect(probe.wakeCount, 0);
      await remove(tester);
    },
  );

  testWidgets(
    'equal LTE levels still paint and acknowledge each sequence once',
    (tester) async {
      final probe = Probe()..permitted = true;
      await show(tester, probe.app(marks: const RepaintBoundary(child: lock)));
      expect(probe.receipts, ['alioth-x55-drawn-1-82000-4']);
      probe.raw = second;
      probe.uptime = 83000;
      await tester.pump(const Duration(seconds: 1));
      await tester.pump();
      expect(signal(tester).x55!.reading.sequence, 2);
      expect(probe.receipts, [
        'alioth-x55-drawn-1-82000-4',
        'alioth-x55-drawn-2-83000-4',
      ]);
      expect(probe.wakeCount, 1);
      await tester.pump(const Duration(seconds: 3));
      expect(probe.receipts.length, 2);
      probe.raw = first;
      await tester.pump(const Duration(seconds: 1));
      await tester.pump();
      expect(signal(tester).mark, CellularMark.unavailable);
      expect(signal(tester).x55, isNull);
      await remove(tester);
    },
  );

  // Tenth K40 trial, times relative to module load in k40-x55-radio-status.json.
  // Use that same origin for the simulated boot clock. The timer queue and
  // the reader must see time advance together between the two publications.
  for (final row in [bar, lock]) {
    testWidgets(
      'K40 8.126 s sample interval, hold and withdrawal on ${row.runtimeType}',
      (tester) async {
        final probe = Probe()
          ..permitted = true
          ..raw = ''
          ..uptime = 81000;

        Future<void> advanceTo(int ms) async {
          expect(ms, greaterThanOrEqualTo(probe.uptime));
          while (probe.uptime < ms) {
            final step = (ms - probe.uptime).clamp(1, 100).toInt();
            probe.uptime += step;
            await tester.pump(Duration(milliseconds: step));
            await tester.pump();
          }
        }

        await show(
          tester,
          probe.app(
            marks: RepaintBoundary(key: _rowKey, child: row),
          ),
        );
        expect(probe.receipts, isEmpty);
        await verifyInk(tester, 0, unavailable: true);

        await advanceTo(81922);
        probe.raw = 'X55v1 1 81920 no-sim searching lte -90\n';
        await advanceTo(82000);
        await verifyInk(tester, 3);
        expect(probe.receipts, ['alioth-x55-drawn-1-81920-3']);

        // The second sample is withheld until the strength check completes.
        await advanceTo(90048);
        expect(signal(tester).x55!.reading.sequence, 1);
        await advanceTo(90064);
        probe.raw = 'X55v1 2 90040 no-sim searching lte -90\n';
        await advanceTo(91000);
        await verifyInk(tester, 3);
        expect(probe.receipts, [
          'alioth-x55-drawn-1-81920-3',
          'alioth-x55-drawn-2-90040-3',
        ]);

        // The first sample has long expired by the end of the second hold.
        await advanceTo(98063);
        await verifyInk(tester, 3);
        await advanceTo(98084);
        probe.raw = '';
        await advanceTo(99000);
        expect(signal(tester).x55, isNull);
        expect(signal(tester).mark, CellularMark.unavailable);
        expect(probe.receipts.length, 2);
        expect(probe.wakeCount, 1);
        await verifyInk(tester, 0, unavailable: true);
        await remove(tester);
      },
    );
  }

  testWidgets('a built offstage row cannot acknowledge an unseen measurement', (
    tester,
  ) async {
    final probe = Probe();
    final hidden = ValueNotifier(true);
    await show(
      tester,
      probe.app(
        marks: ValueListenableBuilder<bool>(
          valueListenable: hidden,
          child: bar,
          builder: (_, value, child) => Offstage(offstage: value, child: child),
        ),
      ),
    );
    expect(find.byType(SignalGlyph, skipOffstage: false), findsOneWidget);
    expect(probe.receipts, isEmpty);
    hidden.value = false;
    await tester.pump();
    await tester.pump();
    expect(probe.receipts, ['alioth-x55-drawn-1-82000-4']);
    await remove(tester);
    hidden.dispose();
  });

  testWidgets('a changed or expired file cannot acknowledge earlier paint', (
    tester,
  ) async {
    final probe = Probe();
    final pending = Completer<String>();
    probe.reader = () async => probe.reads == 1 ? first : pending.future;
    await show(tester, probe.app());
    expect(signal(tester).level, 4);
    expect(probe.reads, 2);
    probe.uptime = 94000;
    pending.complete(first);
    await tester.pump();
    expect(probe.receipts, isEmpty);
    await tester.pump(const Duration(seconds: 1));
    await tester.pump();
    expect(signal(tester).mark, CellularMark.unavailable);
    expect(signal(tester).x55, isNull);
    await remove(tester);
  });

  testWidgets('no receipt after a painted row has been disposed', (
    tester,
  ) async {
    final probe = Probe();
    final pending = Completer<String>();
    probe.reader = () async => probe.reads == 1 ? first : pending.future;
    await show(tester, probe.app());
    expect(probe.reads, 2);
    await remove(tester);
    pending.complete(first);
    await tester.pump();
    expect(probe.receipts, isEmpty);
  });

  for (final allowed in [false, true]) {
    testWidgets(
      'sleeping lock keeps polling until 82s, wake allowed=$allowed',
      (tester) async {
        final probe = Probe()
          ..permitted = allowed
          ..raw = '';
        await show(
          tester,
          probe.app(
            marks: const FadeSnapshot(
              opacity: kAlwaysDismissedAnimation,
              child: lock,
            ),
          ),
        );
        await tester.pump(const Duration(seconds: 81));
        expect(probe.wakeCount, 0);
        expect(probe.receipts, isEmpty);
        expect(signal(tester).mark, CellularMark.unavailable);
        expect(signal(tester).x55, isNull);
        probe.raw = first;
        await tester.pump(const Duration(seconds: 1));
        await tester.pump();
        expect(probe.starts, 1);
        expect(probe.reads, greaterThan(1));
        expect(probe.wakeCount, allowed ? 1 : 0);
        expect(signal(tester).level, 4);
        expect(probe.receipts, isEmpty);
        await remove(tester);

        // Mount a new view. Neither a previously absent wake marker nor a
        // successful wake should be re-evaluated for a subsequent view.
        probe.permitted = true;
        await show(tester, probe.app(marks: lock));
        expect(probe.starts, 2);
        expect(probe.wakeCount, allowed ? 1 : 0);
        expect(probe.receipts, ['alioth-x55-drawn-1-82000-4']);
        await remove(tester);
      },
    );
  }

  testWidgets('airplane and powered-off modem never start a trial stream', (
    tester,
  ) async {
    final probe = Probe()..permitted = true;
    for (final view in [
      probe.app(airplane: true),
      probe.app(
        mobile: const MobileNetworkSnapshot(
          modemPath: '/m',
          radioPowered: false,
        ),
      ),
    ]) {
      await show(tester, view);
      expect(find.bySemanticsLabel('Airplane mode'), findsOneWidget);
      expect(find.byType(SignalGlyph), findsNothing);
      await remove(tester);
    }
    expect(probe.starts, 0);
    expect(probe.wakeCount, 0);
    expect(probe.receipts, isEmpty);
  });

  testWidgets('a present SIM, lock or existing bearer has priority', (
    tester,
  ) async {
    final probe = Probe();
    const connected = MobileNetworkSnapshot(
      modemPath: '/m',
      simPath: '/s',
      simPresence: MobileSimPresence.present,
      registered: true,
      connected: true,
      strength: 72,
      technology: '4G',
      managerAvailable: true,
      enabled: true,
      hardwareEnabled: true,
    );
    await show(tester, probe.app(mobile: connected));
    expect(find.text('4G'), findsOneWidget);
    expect(signal(tester).mark, CellularMark.bars);
    expect(signal(tester).level, 3);
    await remove(tester);
    for (final lock in [true, false]) {
      await show(
        tester,
        probe.app(
          mobile: MobileNetworkSnapshot(
            modemPath: '/m',
            simPath: '/s',
            simPresence: MobileSimPresence.present,
            managerAvailable: true,
            unlockRequired: lock ? 2 : 1,
          ),
        ),
      );
      expect(
        signal(tester).mark,
        lock ? CellularMark.locked : CellularMark.noService,
      );
      expect(signal(tester).active, isFalse);
      expect(signal(tester).level, 0);
      await remove(tester);
    }
    for (final status in [
      const MobileNetworkSnapshot(connected: true),
      const MobileNetworkSnapshot(registered: true),
      const MobileNetworkSnapshot(simPath: '/s'),
    ]) {
      await show(tester, probe.app(mobile: status));
      expect(find.byType(SignalGlyph), findsNothing);
      await remove(tester);
    }
    expect(probe.starts, 0);
  });

  testWidgets(
    'confirmed absent SIM displays measured LTE bars and a cross until removal',
    (tester) async {
      const absent = MobileNetworkSnapshot(
        modemPath: '/m',
        simPresence: MobileSimPresence.absent,
      );
      for (final (level, power) in [-140, -115, -105, -95, -85].indexed) {
        final probe = Probe()..raw = first.replaceFirst('-78', '$power');
        await show(
          tester,
          probe.app(
            mobile: absent,
            marks: const RepaintBoundary(key: _rowKey, child: bar),
          ),
        );
        expect(signal(tester).mark, CellularMark.noService);
        expect(signal(tester).level, level);
        expect(probe.receipts, ['alioth-x55-drawn-1-82000-$level']);
        await verifyInk(tester, level);
        probe.raw = '';
        await tester.pump(const Duration(seconds: 1));
        await tester.pump();
        expect(find.byType(SignalGlyph), findsNothing);
        await remove(tester);
      }
    },
  );
}
