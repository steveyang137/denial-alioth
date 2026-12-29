part of 'x55_status.dart';

const _liveDirectory = '/run/alioth-x55-live';
const _idlePoll = Duration(seconds: 10);
final _liveLine = RegExp(
  r'^X55v2 ([1-9][0-9]{0,9}) (0|[1-9][0-9]{0,15}) no-sim (searching|not_registered) lte (-[1-9][0-9]{1,2})\n$',
);

X55Reading? parseX55Live(String raw, int nowMs) {
  final m = _liveLine.firstMatch(raw);
  if (m == null) return null;
  final sequence = int.parse(m[1]!);
  final timeMs = int.parse(m[2]!);
  final rsrp = int.parse(m[4]!);
  if (sequence > 2147483647 ||
      timeMs % 10 != 0 ||
      timeMs > nowMs ||
      nowMs - timeMs >= _validMs ||
      rsrp < -140 ||
      rsrp > -44) {
    return null;
  }
  return (sequence: sequence, timeMs: timeMs, registration: m[3]!, rsrp: rsrp);
}

// The system service atomically replaces a regular file under /run.
// Missing file or directory means that there is no active publisher.
Future<String?> readX55Live({String directory = _liveDirectory}) async {
  if (await FileSystemEntity.type(directory, followLinks: false) !=
      FileSystemEntityType.directory) {
    return null;
  }
  final path = '$directory/reading';
  if (await FileSystemEntity.type(path, followLinks: false) !=
      FileSystemEntityType.file) {
    return null;
  }
  return File(path).openRead(0, 96).transform(ascii.decoder).join();
}

// The publisher never reuses a sequence in this boot. Keep this check
// across provider disposal when the user switches between shell surfaces.
class X55LiveHistory {
  X55Reading? _last;
  bool _withdrawn = false;

  void withdraw() => _withdrawn = true;

  bool accept(X55Reading value) {
    final last = _last;
    if (last != null) {
      if (value == last) return !_withdrawn;
      if (value.sequence <= last.sequence || value.timeMs <= last.timeMs) {
        return false;
      }
    }
    _last = value;
    _withdrawn = false;
    return true;
  }
}

final _bootHistory = X55LiveHistory();

Stream<X55Sample?> observeX55(void Function() displayOn) {
  final live = x55LiveStatus(
    read: readX55Live,
    now: () =>
        x55BootMs(File('/proc/uptime').readAsStringSync(encoding: ascii)),
    history: _bootHistory,
  );
  if (!File(_bootMarker).existsSync()) return live;
  return selectX55Source(live: live, trial: _observeTrial(displayOn));
}

// On a marked kernel either service can arrive well after the desktop.
// They are mutually exclusive for a boot. Stop the unused reader as soon
// as the first valid sample identifies the publishing service.
Stream<X55Sample?> selectX55Source({
  required Stream<X55Sample?> live,
  required Stream<X55Sample?> trial,
}) {
  final output = StreamController<X55Sample?>();
  StreamSubscription<X55Sample?>? liveSub;
  StreamSubscription<X55Sample?>? trialSub;
  bool? useLive;
  void publish(bool fromLive, X55Sample? value) {
    if (!output.hasListener) return;
    if (useLive == null && value != null) {
      useLive = fromLive;
      if (fromLive) {
        unawaited(trialSub?.cancel());
        trialSub = null;
      } else {
        unawaited(liveSub?.cancel());
        liveSub = null;
      }
    }
    if (useLive == null || useLive == fromLive) output.add(value);
  }

  output.onListen = () {
    liveSub = live.listen((value) => publish(true, value));
    trialSub = trial.listen((value) => publish(false, value));
  };
  output.onPause = () {
    liveSub?.pause();
    trialSub?.pause();
  };
  output.onResume = () {
    liveSub?.resume();
    trialSub?.resume();
  };
  output.onCancel = () {
    unawaited(liveSub?.cancel());
    unawaited(trialSub?.cancel());
  };
  return output.stream;
}

// Live samples never request display power or a paint receipt. Timers
// belong to a single subscription shared by the visible shell surfaces.
Stream<X55Sample?> x55LiveStatus({
  required Future<String?> Function() read,
  required int Function() now,
  required X55LiveHistory history,
}) {
  final output = StreamController<X55Sample?>();
  Timer? refreshTimer;
  Timer? deadline;
  AppLifecycleListener? lifecycle;
  X55Reading? current;
  var announced = false;
  var generation = 0;
  var hidden = false;

  bool isActive(int token) =>
      token == generation && output.hasListener && !output.isPaused && !hidden;

  void clear({bool withdraw = true}) {
    deadline?.cancel();
    if (withdraw) history.withdraw();
    if (current == null && announced) return;
    current = null;
    announced = true;
    if (output.hasListener) output.add(null);
  }

  void update(X55Reading value, int at) {
    if (!history.accept(value)) {
      clear();
      return;
    }
    if (current == value) return;
    deadline?.cancel();
    current = value;
    announced = true;
    // A repeated file cannot renew a sample or postpone its original expiry.
    deadline = Timer(
      Duration(milliseconds: _validMs - (at - value.timeMs)),
      clear,
    );
    output.add(X55Sample._(value, null));
  }

  Future<void> refresh() async {
    final token = generation;
    if (!isActive(token)) return;
    var delay = _idlePoll;
    try {
      final raw = await read().timeout(_poll);
      if (!isActive(token)) return;
      if (raw == null) {
        clear();
        return;
      }
      final at = now();
      final value = parseX55Live(raw, at);
      if (value == null) {
        clear();
        return;
      }
      delay = _poll;
      update(value, at);
    } on Exception {
      if (isActive(token)) clear();
    } finally {
      if (isActive(token)) {
        refreshTimer = Timer(delay, () => unawaited(refresh()));
      }
    }
  }

  void suspend() {
    generation++;
    refreshTimer?.cancel();
    clear(withdraw: false);
  }

  bool background(AppLifecycleState? state) =>
      state == AppLifecycleState.hidden || state == AppLifecycleState.paused;

  output.onListen = () {
    hidden = background(SchedulerBinding.instance.lifecycleState);
    lifecycle = AppLifecycleListener(
      onStateChange: (state) {
        final wasHidden = hidden;
        hidden = background(state) || state == AppLifecycleState.detached;
        if (hidden == wasHidden) return;
        suspend();
        if (!hidden) unawaited(refresh());
      },
    );
    if (!hidden) unawaited(refresh());
  };
  output.onPause = suspend;
  output.onResume = () => unawaited(refresh());
  output.onCancel = () {
    generation++;
    refreshTimer?.cancel();
    deadline?.cancel();
    lifecycle?.dispose();
  };
  return output.stream;
}
