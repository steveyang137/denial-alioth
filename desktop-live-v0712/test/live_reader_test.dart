import 'dart:async';
import 'dart:io';

import 'package:flutter/widgets.dart';
import 'package:flutter_test/flutter_test.dart';

import '../lib/x55_status.dart';

const first = 'X55v2 1 10000 no-sim searching lte -90\n';
const next = 'X55v2 2 15000 no-sim not_registered lte -113\n';

class Reader {
  int now = 10000;
  int polls = 0;
  String? line = first;
  Future<String?> Function()? reader;
  final accepted = X55LiveHistory();
  final events = <X55Sample?>[];

  Stream<X55Sample?> observe() => x55LiveStatus(
    history: accepted,
    read: () async {
      polls++;
      if (reader != null) return reader!();
      return line;
    },
    now: () => now,
  );

  StreamSubscription<X55Sample?> start() => observe().listen(events.add);
}

const second = Duration(seconds: 1);

void main() {
  test(
    'v2 accepts canonical LTE measurements only, including the exact endpoints',
    () {
      expect(parseX55Live(first, 10000)!.level, 3);
      expect(parseX55Live(next, 15000)!.level, 1);
      expect(parseX55Live(first, 9999), isNull);
      expect(parseX55Live(first, 21999)!.sequence, 1);
      expect(parseX55Live(first, 22000), isNull);
      expect(
        parseX55Live(
          'X55v2 2147483647 0 no-sim searching lte -140\n',
          100,
        )!.level,
        0,
      );
      expect(
        parseX55Live(
          'X55v2 3 20000 no-sim not_registered lte -44\n',
          20000,
        )!.level,
        4,
      );
      for (final raw in [
        '',
        first.trimRight(),
        '$first\n',
        '$first$first',
        '$first\u0000',
        first.replaceFirst('\n', '\r\n'),
        first.replaceFirst(' ', '\t'),
        first.replaceFirst(' ', '  '),
        first.replaceFirst('X55v2', 'X55v1'),
        first.replaceFirst('no-sim', 'sim'),
        first.replaceFirst('searching', 'registered'),
        first.replaceFirst('lte', 'nr5g'),
        for (final seq in ['-1', '0', '01', '+1', '１', '2147483648', '9' * 24])
          first.replaceFirst(' 1 ', ' $seq '),
        for (final stamp in ['-1', '10001', '00010', '1e4', '123.45', '9' * 24])
          first.replaceFirst('10000', stamp),
        for (final power in ['-141', '-43', '-090', '0', '255', '-87.4'])
          first.replaceFirst('-90', power),
      ]) {
        expect(parseX55Live(raw, 11000), isNull, reason: raw);
      }
    },
  );

  test('the reader bounds files and ignores symlinks at either path', () async {
    final temp = await Directory.systemTemp.createTemp('x55-reader-');
    addTearDown(() => temp.delete(recursive: true));
    final dir = Directory('${temp.path}/live')..createSync();
    final file = File('${dir.path}/reading');
    Future<String?> read() => readX55Live(directory: dir.path);
    expect(await read(), isNull);
    file.writeAsStringSync(first);
    expect(await read(), first);
    file.writeAsStringSync(first * 100);
    final bounded = (await read())!;
    expect(bounded.length, 96);
    expect(parseX55Live(bounded, 10000), isNull);
    file.writeAsBytesSync([255]);
    await expectLater(read(), throwsFormatException);
    file.writeAsStringSync(next);
    final other = file.renameSync('${temp.path}/other');
    Link(file.path).createSync(other.path);
    expect(await read(), isNull);
    Link(file.path).deleteSync();
    other.renameSync(file.path);
    final alias = Link('${temp.path}/alias')..createSync(dir.path);
    expect(await readX55Live(directory: alias.path), isNull);
    expect(await read(), next);
  });

  testWidgets(
    'late startup, withdrawal and remount respect the boot sequence',
    (tester) async {
      final r = Reader()..line = null;
      var sub = r.start();
      await tester.pump();
      expect(r.events, [null]);
      r.line = first;
      await tester.pump(const Duration(milliseconds: 9999));
      expect(r.polls, 1);
      await tester.pump(const Duration(milliseconds: 1));
      expect(r.events.last!.reading.sequence, 1);
      r.line = null;
      await tester.pump(second);
      expect(r.events.last, isNull);
      unawaited(sub.cancel());
      r.line = first;
      sub = r.start();
      await tester.pump();
      expect(r.events.last, isNull);
      r.now = 15000;
      r.line = next;
      await tester.pump(second);
      expect(r.events.last!.reading.sequence, 2);
      unawaited(sub.cancel());
      final polls = r.polls;
      await tester.pump(const Duration(minutes: 1));
      expect(r.polls, polls);
    },
  );

  testWidgets(
    're-reading the same file neither repaints nor renews the deadline',
    (tester) async {
      final r = Reader();
      final sub = r.start();
      await tester.pump();
      r.now = 21999;
      await tester.pump(const Duration(milliseconds: 11999));
      expect(r.events.single!.reading.sequence, 1);
      r.now = 22000;
      await tester.pump(const Duration(milliseconds: 1));
      expect(r.events.length, 2);
      expect(r.events.last, isNull);
      unawaited(sub.cancel());
    },
  );

  testWidgets('same-number changes, rewinds and older timestamps are refused', (
    tester,
  ) async {
    final r = Reader()
      ..now = 21000
      ..line = next;
    final sub = r.start();
    await tester.pump();
    for (final changed in [
      next.replaceFirst('-113', '-44'),
      next,
      first,
      'X55v2 1 16000 no-sim searching lte -80\n',
      'X55v2 3 15000 no-sim searching lte -80\n',
      'X55v2 4 14000 no-sim searching lte -80\n',
    ]) {
      r.line = changed;
      await tester.pump(second);
      expect(r.events.last, isNull, reason: changed);
    }
    r.line = 'X55v2 5 20000 no-sim searching lte -70\n';
    await tester.pump(second);
    expect(r.events.last!.reading.level, 4);
    expect(r.events.length, 3);
    unawaited(sub.cancel());
  });

  testWidgets(
    'a timed-out read cannot keep bars lit or publish after timeout',
    (tester) async {
      final r = Reader()..now = 20500;
      final pending = Completer<String?>();
      final sub = r.start();
      await tester.pump();
      r.reader = () => pending.future;
      await tester.pump(const Duration(milliseconds: 1500));
      expect(r.events.last, isNull);
      await tester.pump(second);
      pending.complete(next);
      await tester.pump();
      expect(r.events.length, 2);
      unawaited(sub.cancel());
    },
  );

  testWidgets('pause and cancellation discard late async results', (
    tester,
  ) async {
    final pending = Completer<String?>();
    final r = Reader()..reader = (() => pending.future);
    final sub = r.start();
    await tester.pump();
    sub.pause();
    await tester.pump(const Duration(milliseconds: 10));
    r.reader = null;
    r.line = next;
    r.now = 15000;
    sub.resume();
    await tester.pump();
    expect(r.events.last!.reading.sequence, 2);
    pending.complete(first);
    await tester.pump();
    expect(r.events.last!.reading.sequence, 2);
    final late = Completer<String?>();
    r.reader = () => late.future;
    await tester.pump(second);
    unawaited(sub.cancel());
    late.complete(null);
    await tester.pump(const Duration(seconds: 15));
    expect(r.events.last!.reading.sequence, 2);
    expect(r.polls, 3);
  });

  testWidgets(
    'a suspended shell stops polling and rechecks boottime before resuming',
    (tester) async {
      final r = Reader();
      final sub = r.start();
      await tester.pump();
      expect(r.events.single!.reading.sequence, 1);
      final state = tester.binding.handleAppLifecycleStateChanged;
      state(AppLifecycleState.inactive);
      state(AppLifecycleState.hidden);
      state(AppLifecycleState.paused);
      await tester.pump(const Duration(minutes: 1));
      expect(r.events.last, isNull);
      expect(r.polls, 1);
      r.now = 80000;
      state(AppLifecycleState.hidden);
      state(AppLifecycleState.inactive);
      state(AppLifecycleState.resumed);
      await tester.pump();
      expect(r.polls, 2);
      expect(r.events.last, isNull);
      r.line = 'X55v2 9 80000 no-sim searching lte -101\n';
      await tester.pump(const Duration(seconds: 10));
      expect(r.events.last!.reading.level, 2);
      unawaited(sub.cancel());
    },
  );
}
