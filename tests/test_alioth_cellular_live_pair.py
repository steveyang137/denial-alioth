"""Continuous no-SIM service against the real C IPCR callbacks, with simulated clocks."""
import ctypes
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
IPCR = runpy.run_path(str(HERE / "test_alioth_cellular_live_ipcr.py"))
RUNTIME = runpy.run_path(str(HERE / "test_alioth_cellular_live_runtime.py"))
MONITOR = RUNTIME["MONITOR"]


def build_fixture(work, host):
    host.stage(work)
    shutil.copyfile(IPCR["LIVE"] / "test-pair.c", work / "test-pair.c")
    flags = [flag if flag != "test-live.c" else "test-pair.c" for flag in IPCR["FLAGS"]]
    subprocess.run(["cc", "-shared", "-fPIC", *flags], cwd=work, check=True, timeout=40)
    lib = ctypes.CDLL(str(work / "replay"))
    lib.mock_begin.restype = lib.mock_end.restype = None
    lib.mock_end.argtypes = [ctypes.c_uint]
    lib.mock_send.argtypes = [ctypes.c_uint64, ctypes.c_char_p, ctypes.c_size_t]
    lib.mock_reply.argtypes = [ctypes.c_char_p, ctypes.c_uint]
    lib.mock_reply.restype = lib.mock_link.restype = ctypes.c_char_p
    lib.mock_begin()
    return lib


class ContinuousStatus(unittest.TestCase):
    def test_live_service_and_driver(self):
        # Set ALIOTH_X55_E2E for three transaction wraps and >72 simulated
        # hours. The short run also crosses two simulated system sleeps.
        target = 52000 if os.environ.get("ALIOTH_X55_E2E") == "1" else 1610
        host = IPCR["LiveIpcr"]()
        case = RUNTIME["Runtime"]()
        self.addCleanup(host.doCleanups)
        self.addCleanup(case.doCleanups)
        case.setUp()
        t = case.t
        peer = MONITOR["Peer"]()
        lib = build_fixture(case.root, host)
        peer.clock_gettime_ns = lambda clock: int(peer.clock_gettime(clock) * 1e9)
        previous = samples = withdrawals = sleeps = wraps = 0
        file = case.area / "reading"

        def write(data):
            nonlocal wraps
            peer.write(data)
            self.assertEqual(lib.mock_send(int(peer.now * 1e9), data, len(data)), 0)
            if data != b"drop\n" and len(peer.sent) > 1 and (len(peer.sent) - 1) % 65535 == 0:
                wraps += 1

        def read():
            reply = peer.read()
            if reply is None:
                return None
            raw = lib.mock_reply(reply, len(reply))
            result = bytes.fromhex(raw.decode("ascii"))
            self.assertEqual(result, reply)
            return result

        def status(path):
            self.assertEqual(path, t["RADIO_DRIVER"] / "link_status")
            return lib.mock_link().decode("ascii") if peer.now >= 2.5 else "idle\n"

        advance = peer.sleep

        def pause(seconds):
            nonlocal sleeps
            advance(seconds)
            # Only BOOTTIME advances during sleep. Inject the gap while idle
            # after a completed measurement, never in the middle of a reply.
            if not peer.pending and peer.signals == (sleeps + 1) * 800:
                self.assertTrue(file.is_file())
                peer.sleep_offset += 90
                sleeps += 1

        peer.sleep = pause

        def observe(guard, reading):
            def withdraw():
                nonlocal withdrawals
                if reading.valid:
                    withdrawals += 1
                reading.clear()
                self.assertFalse(file.exists())

            guard.withdraw = withdraw

            def publish(registration, rsrp):
                nonlocal previous, samples
                guard.check()
                self.assertEqual(withdrawals, sleeps)
                reading.update(registration, rsrp)
                samples += 1
                self.assertEqual(reading.sequence, samples)
                self.assertGreater(reading.stamp, previous)
                self.assertEqual(file.read_text(),
                                 f"X55v2 {samples} {reading.stamp} no-sim {registration} lte {rsrp}\n")
                previous = reading.stamp
                if samples == target:
                    raise t["NormalStop"]("stop")

            t["live_monitor"](peer.handles, guard, publish, withdraw, peer.ready)

        t.update(time=peer, live_clock=lambda: peer.now + peer.sleep_offset, controller=lambda: "mhi4",
                 drain=peer.drain, radio_sample=peer.sample, status=status, radio_write=write, radio_read=read,
                 handset=lambda **kwargs: None, system_shape=lambda: None, bring_up=observe)
        t["run_live"]()
        total = 24 + 5 * (target - 1)
        self.assertEqual((peer.closed, peer.answers, len(peer.sent)), (total,) * 3)
        self.assertEqual(peer.kinds, MONITOR["START"] + MONITOR["READS"] * (target - 1))
        self.assertEqual((samples, sleeps, withdrawals, wraps),
                         (target, (target - 1) // 800, (target - 1) // 800 + 1, (total - 1) // 65535))
        self.assertGreater(previous, 5000 * target)
        self.assertFalse(case.pending.exists() or case.area.exists())
        self.assertTrue((case.owner / "completed").is_file())
        lib.mock_end(total)


if __name__ == "__main__":
    unittest.main()
