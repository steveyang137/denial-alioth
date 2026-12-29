"""Daily QMI service exercised only against a synthetic K40 and simulated clocks."""
from pathlib import Path
import runpy
import struct
import time
import unittest


HERE = Path(__file__).resolve().parent
FIXTURE = runpy.run_path(str(HERE / "test_alioth_cellular_radio_status_probe.py"))
POWER = FIXTURE["POWER"]
LIB = FIXTURE["LIB"] + "\n" + (HERE.parent / "cellular/live/monitor.py").read_text()
field = FIXTURE["field"]
PAIR = ["card", "physical", "mode"] * 2 + ["serving"]
READS = ["card", "physical", "mode", "serving", "signal"]
START = PAIR + ["lower"] + PAIR + ["enable"] + PAIR + ["signal"]
WIRE = {(11, 0x2f): "card", (11, 0x47): "physical", (2, 0x2d): "mode",
        (3, 0x24): "serving", (3, 0x4f): "signal"}


class Stop(Exception):
    """The caller ended the simulation."""


class Peer:
    CLOCK_BOOTTIME = time.CLOCK_BOOTTIME

    def __init__(self, *, initial=5, finish=2):
        self.lib = {}
        exec(LIB, self.lib)
        self.lib.update(time=self, controller=lambda: "mhi4", drain=self.drain,
                        radio_sample=self.sample, status=self.status,
                        radio_write=self.write, radio_read=self.read, emit=self.unsupported,
                        supply=self.unsupported, radio_status=self.unsupported)
        self.initial = initial
        self.finish = finish
        self.now = self.sleep_offset = self.previous_guard = self.max_interval = 0
        self.guards = self.answers = self.closed = self.signals = self.modes = 0
        self.sent, self.samples, self.events, self.ready_calls = [], [], [], []
        self.faults, self.delays = {}, {}
        self.pending = self.current = None
        self.guard_stop = self.lost = self.disconnected = self.incomplete = float("inf")
        self.handles = (object(), object())
        self.commands = []
        self.burst = False
        self.short_waits = 0

    def unsupported(self, *args, **kwargs):
        raise AssertionError("one-shot service, log or charger check called")

    def monotonic(self):
        return self.now

    def clock_gettime(self, clock):
        assert clock == time.CLOCK_BOOTTIME
        return self.now + self.sleep_offset

    def sleep(self, seconds):
        assert 0 < seconds <= 0.1
        if seconds == 0.002:
            self.short_waits += 1
        self.now += seconds

    def drain(self, bus, fd, ctrl, phases, opened):
        assert (bus, fd) == self.handles and ctrl == "mhi4"
        if self.now >= 2.5:
            phases[:] = ["sbl", "amss"]
            opened.update([6, 8, 21])

    def sample(self, ctrl):
        assert ctrl == "mhi4"
        good = 2.5 <= self.now < self.lost
        return dict(driver="amss" if good else "bhi", cached="amss" if good else "sbl",
                    sbl=1, amss=int(good), runtime_bound=good, ipcr_bound=good, error="none",
                    requested=[6, 8], ended=[6, 8], unknown=0)

    def status(self, path):
        assert path == self.lib["RADIO_DRIVER"] / "link_status"
        if self.now < 2.5 or self.now >= self.disconnected:
            return "idle\n"
        services = 7 if self.now < self.incomplete else 5
        return (f"hello=1 announcements=3 services={services} target=1 "
                f"sent={len(self.sent)} answers={self.answers} ignored=0\n")

    def write(self, payload):
        if payload == b"drop\n":
            assert self.pending is not None
            self.pending = None
            self.closed += 1
            return
        assert not self.pending and self.closed == len(self.sent)
        assert payload.endswith(b"\n")
        raw = bytes.fromhex(payload.decode("ascii"))
        service, flag, txn, msg, size = struct.unpack_from("<BBHHH", raw)
        assert flag == 0 and txn == len(self.sent) % 65535 + 1
        assert len(raw) == 8 + size
        if (service, msg) == (2, 0x2e):
            assert raw[6:] in (b"\4\0\1\1\0\1", b"\4\0\1\1\0\0")
            kind = "lower" if raw[-1] else "enable"
        else:
            assert size == 0
            kind = WIRE[service, msg]
        self.sent.append((kind, self.now))
        total = len(self.sent)
        if total <= 24 or 65534 <= total <= 65537:
            self.commands.append((total, txn))
        if kind == "mode":
            sequence = [5, 5, 1, 1] if self.initial == 5 else [self.initial] * 2
            mode = sequence[self.modes] if self.modes < len(sequence) else 0
            result = field(1, bytes([mode]))
            self.modes += 1
        elif kind == "card":
            result = POWER["TRAY"]["logical"]()
        elif kind == "physical":
            result = POWER["physical"](1, 1)
        elif kind == "serving":
            result = FIXTURE["SEARCHING" if self.signals % 2 == 0 else "IDLE"]
        elif kind == "signal":
            self.signals += 1
            result = FIXTURE["signal"](-78 if self.signals % 2 else -114)
        else:
            result = b""
        result = self.faults.get(total, result)
        if result is None:
            reply = None
        else:
            body = (field(2, struct.pack("<HH", 1, result)) if isinstance(result, int)
                    else field(2, bytes(4)) + result)
            reply = struct.pack("<BHHH", 2, txn, msg, len(body)) + body
        self.pending = (self.now + self.delays.get(total, 0), reply)

    def read(self):
        when, reply = self.pending
        if self.now >= when and reply is not None:
            self.answers += 1
            return reply
        return None

    def guard(self):
        self.guards += 1
        self.max_interval = max(self.max_interval, self.now - self.previous_guard)
        self.previous_guard = self.now
        if self.now >= self.guard_stop:
            raise Stop("environment")
        return self.burst

    def ready(self):
        self.ready_calls.append(self.now)

    def publish(self, registration, rsrp):
        self.current = (registration, rsrp)
        self.samples.append((self.now, self.current))
        self.events.append(self.current)
        if len(self.samples) == self.finish:
            raise Stop("finished")

    def withdraw(self):
        self.current = None
        self.events.append(None)

    def run(self):
        self.lib["live_monitor"](self.handles, self.guard, self.publish, self.withdraw, self.ready)

    @property
    def kinds(self):
        return [kind for kind, _ in self.sent]


class LiveMonitor(unittest.TestCase):
    def verify(self, peer, reason="finished"):
        error = Stop if reason in ("finished", "environment") else peer.lib["TrialStop"]
        with self.assertRaisesRegex(error, reason):
            peer.run()
        self.assertIsNone(peer.current)
        self.assertIsNone(peer.events[-1])
        self.assertEqual(peer.closed, len(peer.sent))
        self.assertIsNone(peer.pending)
        self.assertLessEqual(peer.kinds.count("lower"), 1)
        self.assertLessEqual(peer.kinds.count("enable"), 1)

    def test_exact_boot_paths_and_repeated_read_only_observations(self):
        for initial in (5, 1, 3, 0):
            with self.subTest(initial=initial):
                p = Peer(initial=initial)
                self.verify(p)
                prefix = START if initial == 5 else PAIR + ([] if initial == 0 else ["enable"]) + PAIR + ["signal"]
                self.assertEqual(p.kinds, prefix + READS)
                self.assertEqual(len(p.ready_calls), 1)
                self.assertGreaterEqual(p.ready_calls[0], 4.5)
                self.assertGreaterEqual(p.sent[0][1], 7)
                first = len(prefix) - len(PAIR) - 1
                self.assertGreaterEqual(p.sent[first][1] - p.sent[first - 1][1], 62)
                self.assertGreaterEqual(p.sent[first + 3][1] - p.sent[first][1], 5)
                self.assertGreaterEqual(p.sent[len(prefix)][1] - p.samples[0][0], 5)
                self.assertEqual(p.events, [None, ("searching", -78), ("not_registered", -114), None])
                self.assertLessEqual(p.max_interval, 0.101)

    def test_no_evidence_no_power_change_and_no_retry_on_failure(self):
        for number, result, reason in (
                (1, POWER["UNKNOWN"], "logical_slots"),
                (5, POWER["physical"](1, 2), "physical_slots"),
                (6, POWER["mode"](3), "mode_unconfirmed"),
                (6, POWER["mode"](5, mask=1), "restricted"),
                (7, POWER["REGISTERED"], "unexpected_registration"),
                (8, 52, "qmi_error"), (8, None, "qmi_timeout"),
                (11, POWER["mode"](0), "mode_unconfirmed"),
                (13, POWER["physical"](1, 0), "physical_slots"),
                (14, POWER["mode"](1, locked=1), "restricted"),
                (15, POWER["REGISTERED"], "unexpected_registration"),
                (16, 69, "qmi_error"), (16, None, "qmi_timeout"),
                (17, POWER["UNKNOWN"], "logical_slots"),
                (19, POWER["mode"](1), "mode_unconfirmed"),
                (21, POWER["physical"](2, 1), "physical_slots"),
                (22, POWER["mode"](0, mask=128), "restricted"),
                (23, POWER["REGISTERED"], "unexpected_registration"),
                (24, 74, "qmi_error")):
            with self.subTest(number=number, result=result):
                p = Peer()
                p.faults[number] = result
                self.verify(p, reason)
                self.assertEqual(p.kinds, START[:number])
                self.assertFalse(p.samples)
                if result is None:
                    self.assertAlmostEqual(p.now - p.sent[-1][1], 8, delta=0.022)

    def test_recheck_every_group_and_clear_on_fault(self):
        for number, result, reason in (
                (25, POWER["UNKNOWN"], "logical_slots"),
                (26, POWER["physical"](1, 2), "physical_slots"),
                (27, POWER["mode"](0, locked=1), "restricted"),
                (27, POWER["mode"](1), "mode_lost"),
                (28, POWER["REGISTERED"], "unexpected_registration"),
                (29, None, "qmi_timeout"), (29, 69, "qmi_error"),
                (29, field(20, b"\0"), "qmi_format")):
            with self.subTest(number=number, result=result):
                p = Peer()
                p.faults[number] = result
                self.verify(p, reason)
                self.assertEqual(p.kinds, (START + READS)[:number])
                self.assertEqual(p.events, [None, ("searching", -78), None])
                if result is None:
                    self.assertAlmostEqual(p.now - p.sent[-1][1], 3, delta=0.022)

    def test_only_serving_lte_and_valid_rsrp_are_published(self):
        p = Peer()
        p.faults.update({29: b"", 33: POWER["SEARCHING"], 39: FIXTURE["signal"](-43),
                         44: field(0x17, struct.pack("<hh", -60, 25)), 49: FIXTURE["signal"](-141)})
        self.verify(p)
        self.assertEqual(p.events, [None, ("searching", -78)] + [None] * 5 + [("searching", -78), None])
        self.assertEqual(p.kinds, START + READS * 6)
        # A successful but missing first measurement still changes to read-only.
        p = Peer(finish=1)
        p.faults[23] = POWER["SEARCHING"]
        self.verify(p)
        self.assertEqual(p.kinds, START + READS)
        self.assertEqual(p.samples[0][1], ("not_registered", -114))

    def test_link_and_environment_failures_at_startup_and_in_service(self):
        for cause, at, reason in (("lost", 3.5, "mission_lost"), ("incomplete", 0, "services_timeout"),
                                  ("lost", 82, "mission_lost"), ("disconnected", 82, "control_lost"),
                                  ("guard_stop", 40, "environment"), ("guard_stop", 82, "environment")):
            with self.subTest(cause=cause, at=at):
                p = Peer()
                setattr(p, cause, at)
                self.verify(p, reason)
                self.assertEqual(len(p.samples), int(at == 82))
                if at != 0:
                    self.assertLess(p.now, at + 0.36)
        p = Peer()
        p.delays[24] = 2
        p.guard_stop = 82
        self.verify(p, "environment")
        self.assertEqual(p.kinds, START)
        self.assertFalse(p.samples)
        self.assertLess(p.now, 82.022)

    def test_firmware_and_resume_faults_stop_and_withdraw(self):
        for at, state in ((1, {"cached": "firmware_error"}), (82, {"driver": "failed"}),
                          (82, {"cached": "controller_error"})):
            with self.subTest(at=at, state=state):
                p = Peer()
                p.lib["radio_sample"] = lambda ctrl: p.sample(ctrl) | (state if p.now >= at else {})
                self.verify(p, "controller_failed")
                self.assertLess(p.now, at + 0.36)
                self.assertEqual(p.kinds, START if at == 82 else [])
                self.assertEqual(len(p.samples), int(at == 82))

    def test_activity_and_idle_pacing_and_delayed_replies(self):
        p = Peer(finish=3)
        p.delays = {1: 0.4, 16: 0.5, 24: 0.7, 28: 0.51}
        self.verify(p)
        self.assertLess(p.guards, 2500)
        self.assertEqual(p.short_waits, 0)
        p = Peer()
        p.burst = True
        p.guard_stop = 1
        self.verify(p, "environment")
        self.assertGreaterEqual(p.short_waits, 450)
        self.assertFalse(p.ready_calls)

    def test_sequence_errors_and_unsupported_operations(self):
        p = Peer()
        original = p.status
        p.lib["status"] = lambda path: original(path).replace("sent=24 ", "sent=25 ")
        self.verify(p, "query_sequence")
        self.assertFalse(p.samples)
        p = Peer()
        monitor = p.lib["_LiveMonitor"](p.handles, p.guard, p.ready)
        self.assertEqual(monitor.confirm_online(), "online")
        monitor.query("signal")
        for forbidden in ("scan", "strength", "lower", "enable", "physical", "mode", "signal"):
            with self.subTest(kind=forbidden), self.assertRaises(p.lib["TrialStop"]):
                monitor.query(forbidden)
        self.assertEqual(p.kinds, START)
        monitor.txn = 2**32 - 1
        with self.assertRaisesRegex(p.lib["TrialStop"], "query_gate"):
            monitor.query("card")

    def test_ready_failure_stale_response_and_suspended_request(self):
        p = Peer()

        def fail_ready():
            raise Stop("environment")

        p.ready = fail_ready
        self.verify(p, "environment")
        self.assertFalse(p.sent)
        p = Peer()
        original_read = p.read

        def stale():
            raw = original_read()
            if len(p.sent) == 29:
                return raw[:1] + b"\x18\x00" + raw[3:]
            return raw

        p.lib["radio_read"] = stale
        self.verify(p, "qmi_format")
        self.assertEqual(len(p.samples), 1)
        p = Peer()
        original_guard = p.guard

        def resume():
            if p.pending and len(p.sent) == 29:
                p.sleep_offset = 20
            return original_guard()

        p.guard = resume
        self.verify(p, "qmi_timeout")
        self.assertEqual(len(p.samples), 1)

    def test_corrupt_counters_or_ambiguous_control_stop_before_transmit(self):
        for change, reason in (({"sent=0": "sent=4294967296"}, "ipcr_counters"),
                               ({"answers=0": "answers=1"}, "ipcr_counters"),
                               ({"target=1": "target=2"}, "ipcr_counters"),
                               ({"target=1": "target=-99"}, "services_timeout")):
            p = Peer()
            source, replacement = next(iter(change.items()))
            with self.subTest(field=source, value=replacement):
                p.lib["status"] = lambda path: p.status(path).replace(source, replacement)
                self.verify(p, reason)
                self.assertFalse(p.sent)

    def test_wire_id_wrap_and_idle_service_beyond_trial_deadline(self):
        p = Peer(finish=13111)
        self.verify(p)
        self.assertEqual((len(p.sent), p.answers), (65574, 65574))
        self.assertEqual(p.commands[-4:], [(65534, 65534), (65535, 65535), (65536, 1), (65537, 2)])
        self.assertEqual(p.kinds[:24], START)
        self.assertEqual(p.kinds[24:], READS * 13110)
        self.assertEqual(len(p.ready_calls), 1)
        self.assertGreater(p.now, 65535)
        self.assertLess(p.guards, 13111 * 75)


if __name__ == "__main__":
    unittest.main()
