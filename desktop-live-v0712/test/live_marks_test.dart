import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter/widgets.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';

import '../lib/glyphs.dart';
import '../lib/mobile_network_snapshot.dart';
import '../lib/x55_status.dart';
import 'live_reader_test.dart' show Reader, first, next, second;
import 'marks_test.dart' as shell;

Widget view(
  Reader reader,
  Widget row, {
  MobileNetworkSnapshot mobile = const MobileNetworkSnapshot(),
  bool airplane = false,
}) => ProviderScope(
  overrides: [
    x55StatusProvider.overrideWith((_) => reader.observe()),
    mobileNetworkProvider.overrideWithValue(AsyncData(mobile)),
    airplaneModeProvider.overrideWithValue((enabled: airplane)),
  ],
  child: Directionality(
    textDirection: TextDirection.ltr,
    child: MediaQuery(
      data: const MediaQueryData(),
      child: Center(
        child: RepaintBoundary(key: const ValueKey('measured row'), child: row),
      ),
    ),
  ),
);

Future<void> advance(WidgetTester tester, Duration elapsed) async {
  await tester.pump(elapsed);
  await tester.pump();
}

// Exercise the production path selection without touching any system files.
final class _Files extends IOOverrides {
  bool marker = false;
  int markerChecks = 0;
  int reads = 0;
  final unexpected = <String>[];

  @override
  File createFile(String path) => _RecordFile(this, path);

  @override
  Future<FileSystemEntityType> fseGetType(String path, bool followLinks) async {
    if (!followLinks && path == '/run/alioth-x55-live') {
      return FileSystemEntityType.directory;
    }
    if (!followLinks && path == '/run/alioth-x55-live/reading') {
      return FileSystemEntityType.file;
    }
    if (path == '/run/alioth-x55-status/reading')
      return FileSystemEntityType.notFound;
    unexpected.add(path);
    return FileSystemEntityType.notFound;
  }

  @override
  FileSystemEntityType fseGetTypeSync(String path, bool followLinks) {
    unexpected.add(path);
    return FileSystemEntityType.notFound;
  }

  @override
  Directory createDirectory(String path) =>
      throw StateError('unexpected write $path');
}

class _RecordFile extends Fake implements File {
  _RecordFile(this.files, this.path);

  final _Files files;
  @override
  final String path;

  @override
  bool existsSync() {
    if (path != '/sys/firmware/devicetree/base/chosen/denial,x55-boot') {
      throw StateError('unexpected check $path');
    }
    files.markerChecks++;
    return files.marker;
  }

  @override
  Future<bool> exists() async => existsSync();

  @override
  Stream<List<int>> openRead([int? start, int? end]) {
    if (path != '/run/alioth-x55-live/reading' || start != 0 || end != 96) {
      throw StateError('unexpected read $path');
    }
    files.reads++;
    return Stream.value(ascii.encode(first));
  }

  @override
  String readAsStringSync({Encoding encoding = utf8}) {
    if (path == '/proc/uptime') return '10.00 45.80\n';
    throw StateError('unexpected clock $path');
  }
}

void main() {
  for (final marked in [false, true]) {
    testWidgets(
      'v2 production reader never requests power or a receipt, marked=$marked',
      (tester) async {
        final files = _Files()..marker = marked;
        final events = <X55Sample?>[];
        var wakes = 0;
        final sub = IOOverrides.runWithIOOverrides(
          () => observeX55(() {
            wakes++;
          }).listen(events.add),
          files,
        );
        await tester.pump();
        expect(events.single!.reading.sequence, 1);
        events.single!.painted();
        await tester.pump();
        expect(files.markerChecks, greaterThan(0));
        expect(files.reads, 1);
        expect(files.unexpected, isEmpty);
        expect(wakes, 0);
        unawaited(sub.cancel());
        await tester.pump();
      },
    );
  }

  for (final row in [shell.bar, shell.lock]) {
    testWidgets(
      'power4 normal boot and display resume on ${row.runtimeType}',
      (tester) async {
        // Replay the measured startup delay, observed power and median
        // interval from tests/fixtures/k40-x55-live.json. Intermediate
        // publication times and the screen-off window are synthetic.
        final reader = Reader()
          ..now = 20000
          ..line = null;
        await shell.show(tester, view(reader, row));
        await shell.verifyInk(tester, 0, unavailable: true);
        for (var i = 0; i < 8; i++) {
          reader.now += 10000;
          await advance(tester, const Duration(seconds: 10));
        }
        expect(reader.now, 100000);
        expect(shell.signal(tester).x55, isNull);

        void publish(int seq) {
          final stamp = 100400 + (seq - 1) * 5160;
          reader.line = 'X55v2 $seq $stamp no-sim searching lte -81\n';
        }

        // The first publication comes just after an idle poll. The next
        // visible poll picks up the most recent file, not a queued history.
        publish(1);
        reader.now += 5200;
        await advance(tester, const Duration(milliseconds: 5200));
        publish(2);
        reader.now += 4800;
        await advance(tester, const Duration(milliseconds: 4800));
        expect(shell.signal(tester).x55!.reading.sequence, 2);
        publish(3);
        reader.now += 1000;
        await advance(tester, second);
        expect(shell.signal(tester).x55!.reading.sequence, 3);
        expect(
          find.bySemanticsLabel(
            'No SIM, not registered, LTE signal 4 of 4, -81 dBm',
          ),
          findsOneWidget,
        );
        expect(find.text('4G'), findsNothing);
        await shell.verifyInk(tester, 4);

        final state = tester.binding.handleAppLifecycleStateChanged;
        state(AppLifecycleState.inactive);
        state(AppLifecycleState.hidden);
        state(AppLifecycleState.paused);
        final paused = reader.polls;
        publish(16);
        reader.now = 181000;
        await tester.pump(const Duration(seconds: 70));
        expect(reader.polls, paused);
        state(AppLifecycleState.hidden);
        state(AppLifecycleState.inactive);
        state(AppLifecycleState.resumed);
        await advance(tester, Duration.zero);
        expect(shell.signal(tester).x55!.reading.sequence, 16);
        await shell.verifyInk(tester, 4);

        // Even an unchanged four-bar file expires on its original deadline.
        reader.now = 189800;
        await advance(tester, const Duration(milliseconds: 8800));
        expect(shell.signal(tester).x55, isNull);
        await shell.verifyInk(tester, 0, unavailable: true);
        await shell.remove(tester);
      },
    );

    testWidgets(
      'v2 late start, changing power and withdrawal on ${row.runtimeType}',
      (tester) async {
        final r = Reader()..line = null;
        await shell.show(tester, view(r, row));
        await shell.verifyInk(tester, 0, unavailable: true);
        r.line = first;
        await advance(tester, const Duration(seconds: 10));
        expect(shell.signal(tester).mark, CellularMark.noService);
        await shell.verifyInk(tester, 3);
        expect(
          find.bySemanticsLabel(
            'No SIM, not registered, LTE signal 3 of 4, -90 dBm',
          ),
          findsOneWidget,
        );
        expect(find.text('4G'), findsNothing);
        r.now = 15000;
        r.line = next;
        await advance(tester, const Duration(seconds: 5));
        await shell.verifyInk(tester, 1);
        expect(shell.signal(tester).x55!.reading.sequence, 2);
        r.line = null;
        await advance(tester, second);
        expect(shell.signal(tester).x55, isNull);
        await shell.verifyInk(tester, 0, unavailable: true);
        await shell.remove(tester);
      },
    );
  }

  testWidgets(
    'a live provider remains behind airplane mode, SIM lock and connected service',
    (tester) async {
      final r = Reader();
      await shell.show(tester, view(r, shell.bar, airplane: true));
      expect(find.bySemanticsLabel('Airplane mode'), findsOneWidget);
      expect(find.byType(SignalGlyph), findsNothing);
      await shell.remove(tester);
      const locked = MobileNetworkSnapshot(
        modemPath: '/m',
        simPath: '/s',
        simPresence: MobileSimPresence.present,
        managerAvailable: true,
        unlockRequired: 2,
      );
      await shell.show(tester, view(r, shell.lock, mobile: locked));
      expect(shell.signal(tester).mark, CellularMark.locked);
      await shell.remove(tester);
      const connected = MobileNetworkSnapshot(
        modemPath: '/m',
        simPath: '/s',
        simPresence: MobileSimPresence.present,
        registered: true,
        connected: true,
        strength: 50,
        technology: '4G',
        managerAvailable: true,
        enabled: true,
        hardwareEnabled: true,
      );
      await shell.show(tester, view(r, shell.bar, mobile: connected));
      expect(shell.signal(tester).mark, CellularMark.bars);
      expect(shell.signal(tester).level, 2);
      expect(find.text('4G'), findsOneWidget);
      expect(r.polls, 0);
      await shell.remove(tester);
    },
  );

  testWidgets(
    'v1 still receives its authorized first sample well after a marked boot',
    (tester) async {
      final live = Reader()..line = null;
      final events = <X55Sample?>[];
      final trial = shell.Probe()
        ..permitted = true
        ..raw = '';
      final sub = selectX55Source(
        trial: trial.measurements(),
        live: live.observe(),
      ).listen(events.add);
      await tester.pump();
      await advance(tester, const Duration(seconds: 81));
      expect(events, [null]);
      expect(trial.wakeCount, 0);
      trial.raw = shell.first;
      await advance(tester, second);
      expect(events.last!.reading.timeMs, 82000);
      expect(trial.wakeCount, 1);
      final polls = live.polls;
      trial.raw = '';
      await advance(tester, const Duration(seconds: 15));
      expect(live.polls, polls);
      expect(events.last, isNull);
      unawaited(sub.cancel());
    },
  );
}
