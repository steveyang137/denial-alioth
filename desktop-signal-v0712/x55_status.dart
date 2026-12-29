import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter/scheduler.dart';

// Only the temporary no-SIM boot publishes this file. Never invoke a modem
// method, infer registration from power, or expose a network switch here.
const _bootMarker = '/sys/firmware/devicetree/base/chosen/denial,x55-boot';
const _statusPath = '/run/alioth-x55-status/reading';
const _wakePath = '/run/alioth-x55-status/wake';
const _userRun = '/run/user/1000';
const _validMs = 12000;
const _poll = Duration(seconds: 1);

typedef X55Reading = ({
  int sequence,
  int timeMs,
  String registration,
  int rsrp,
});

final _line = RegExp(
  r'^X55v1 ([12]) (0|[1-9][0-9]{0,15}) no-sim (searching|not_registered) lte (-[1-9][0-9]{1,2})\n$',
);
final _uptime = RegExp(r'^([0-9]{1,13})\.([0-9]{2}) [0-9]+\.[0-9]{2}\n$');

// /proc/uptime includes suspend. Linux prints seconds and hundredths.
int x55BootMs(String uptime) {
  final m = _uptime.firstMatch(uptime);
  if (m == null) throw const FormatException('Unexpected uptime');
  return int.parse(m[1]!) * 1000 + int.parse(m[2]!) * 10;
}

X55Reading? parseX55(String raw, int nowMs) {
  final m = _line.firstMatch(raw);
  if (m == null) return null;
  final timeMs = int.parse(m[2]!);
  final rsrp = int.parse(m[4]!);
  if (timeMs > nowMs ||
      nowMs - timeMs >= _validMs ||
      rsrp < -140 ||
      rsrp > -44) {
    return null;
  }
  return (
    sequence: int.parse(m[1]!),
    timeMs: timeMs,
    registration: m[3]!,
    rsrp: rsrp,
  );
}

extension X55Level on X55Reading {
  // Local display thresholds for LTE RSRP in dBm.
  int get level => switch (rsrp) {
    >= -85 => 4,
    >= -95 => 3,
    >= -105 => 2,
    >= -115 => 1,
    _ => 0,
  };

  String get receipt => 'alioth-x55-drawn-$sequence-$timeMs-$level';

  String label(bool chinese) => chinese
      ? '无 SIM 卡，未注册，LTE 信号 $level 格，共 4 格，$rsrp dBm'
      : 'No SIM, not registered, LTE signal $level of 4, $rsrp dBm';
}

Future<String> _readStatus() async {
  if (await FileSystemEntity.type(_statusPath, followLinks: false) !=
      FileSystemEntityType.file) {
    return '';
  }
  // Read more than the largest legal line, but bound even malformed input.
  return File(_statusPath).openRead(0, 96).transform(ascii.decoder).join();
}

void _receipt(X55Reading reading) {
  final path = '$_userRun/${reading.receipt}';
  if (FileSystemEntity.typeSync(_userRun, followLinks: false) ==
          FileSystemEntityType.directory &&
      FileSystemEntity.typeSync(path, followLinks: false) ==
          FileSystemEntityType.notFound) {
    Directory(path).createSync();
  }
}

// One decision per desktop process, including lock/unlock transitions that
// dispose the provider. A missing opt-in never schedules a later retry.
class X55WakeOnce {
  bool _decided = false;

  void decide(bool Function() allowed, void Function() displayOn) {
    if (_decided) return;
    _decided = true;
    if (allowed()) displayOn();
  }
}

final _wakeOnce = X55WakeOnce();

Stream<X55Sample?> observeX55(void Function() displayOn) {
  return x55Status(
    enabled: () => File(_bootMarker).exists(),
    read: _readStatus,
    now: () =>
        x55BootMs(File('/proc/uptime').readAsStringSync(encoding: ascii)),
    acknowledge: _receipt,
    onFirst: () => _wakeOnce.decide(
      () =>
          FileSystemEntity.typeSync(_wakePath, followLinks: false) ==
          FileSystemEntityType.file,
      displayOn,
    ),
  );
}

// One object per reading, shared by the bar, shade and lock screen. Repaint
// on a new sample even when the number of lit bars stays the same.
class X55Sample {
  X55Sample._(this.reading, this._acknowledge);

  final X55Reading reading;
  final Future<void> Function(X55Sample) _acknowledge;
  bool _queued = false;

  // Called by the signal painter only after drawing the bars and cross.
  void painted() {
    if (_queued) return;
    _queued = true;
    SchedulerBinding.instance.addPostFrameCallback((_) {
      unawaited(_acknowledge(this));
    });
  }
}

Stream<X55Sample?> x55Status({
  required Future<bool> Function() enabled,
  required Future<String> Function() read,
  required int Function() now,
  required void Function(X55Reading) acknowledge,
  void Function()? onFirst,
}) {
  final stream = StreamController<X55Sample?>();
  Timer? poll;
  Timer? expiry;
  X55Sample? current;
  X55Reading? last;
  var busy = false;

  void clear() {
    expiry?.cancel();
    if (current == null) return;
    current = null;
    if (stream.hasListener) stream.add(null);
  }

  Future<void> drawn(X55Sample sample) async {
    if (sample != current) return;
    try {
      final raw = await read().timeout(_poll);
      if (sample == current && parseX55(raw, now()) == sample.reading) {
        acknowledge(sample.reading);
      }
    } on Exception {
      // A missing receipt must not affect the desktop.
    }
  }

  Future<void> refresh() async {
    if (busy || !stream.hasListener) return;
    busy = true;
    try {
      final raw = await read().timeout(_poll);
      if (!stream.hasListener) return;
      final at = now();
      final value = parseX55(raw, at);
      if (value == null) {
        clear();
        return;
      }
      if (value == current?.reading) return;
      final previous = last;
      if (previous != null &&
          (value.sequence <= previous.sequence ||
              value.timeMs <= previous.timeMs)) {
        clear();
        return;
      }
      last = value;
      expiry?.cancel();
      current = X55Sample._(value, drawn);
      stream.add(current);
      // A hung read cannot extend the lifetime of the last good sample.
      expiry = Timer(
        Duration(milliseconds: _validMs - (at - value.timeMs)),
        clear,
      );
      // This callback runs on the poll, even if DPMS has stopped frames.
      if (previous == null) onFirst?.call();
    } on Exception {
      clear();
    } finally {
      busy = false;
    }
  }

  Future<void> start() async {
    try {
      if (await enabled() && stream.hasListener) {
        poll = Timer.periodic(_poll, (_) => unawaited(refresh()));
        await refresh();
        return;
      }
    } on Exception {
      // No marker, no polling.
    }
    if (stream.hasListener) stream.add(null);
  }

  stream.onListen = () => unawaited(start());
  stream.onCancel = () {
    poll?.cancel();
    expiry?.cancel();
    current = null;
  };
  return stream.stream;
}
