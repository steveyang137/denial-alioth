"""Offline replay of the supervised K40 status-bar profile. No device access."""
import hashlib
import json
import os
from pathlib import Path
import runpy
import shlex
import stat
import struct
import tempfile
import time
import unittest
from unittest.mock import patch


HERE = Path(__file__).resolve().parent
POWER = runpy.run_path(str(HERE / "test_alioth_cellular_radio_power_probe.py"))
BUNDLE = runpy.run_path(str(POWER["RADIO"] / "bundle_status.py"))
LIB = BUNDLE["status_library"]()
field, physical, mode = (POWER[k] for k in ("field", "physical", "mode"))
SEARCHING = field(1, bytes([2, 0, 0, 0, 1, 8]))
IDLE = field(1, bytes([0, 0, 0, 0, 1, 8]))
SERVING = [POWER["SEARCHING"], POWER["NO_SERVICE"], SEARCHING, IDLE]
STRENGTH = field(1, struct.pack("<bB", -63, 8))


def signal(rsrp):
    return field(20, struct.pack("<bbhh", -63, 0, rsrp, 0))


class StatusReplay(POWER["PowerReplay"]):
    def __init__(self, root, **options):
        super().__init__(library=LIB, **{"serving": SERVING, "signal": [signal(-78), signal(-107)],
                                        "strength": STRENGTH, **options})
        self.trial = self.lib["StatusTrial"]([], 0, self.service)
        # Use a private directory and the current test user's IDs. Exercise
        # the real chmod, descriptor-relative access, rename and removal.
        self.lib.update(STATUS_RUN=str(root), STATUS_OWNER=(os.geteuid(), os.getegid()))
        self.lib["time"].CLOCK_BOOTTIME = time.CLOCK_BOOTTIME
        self.lib["time"].clock_gettime_ns = self.clock
        self.area = root / "alioth-x55-status"
        self.stamps = []
        self.snapshots = []
        self.publish = self.lib["status_publish"]
        self.lib["status_publish"] = self.capture

    def clock(self, clock):
        assert clock == time.CLOCK_BOOTTIME
        nanos = 1_000_009_999_999 + int(self.sec * 1e9)
        self.stamps.append(nanos)
        return nanos

    def capture(self, area, seq, stamp, registration, rsrp):
        self.publish(area, seq, stamp, registration, rsrp)
        self.snapshots.append((self.sec, (self.area / "reading").read_bytes()))


class StatusProbe(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)

    def verify(self, r, published, drawn=0, stop=None):
        if stop is None:
            end = r.run()
            self.assertEqual((end["sent"], end["answers"]), (r.txn, r.answers))
            self.assertIs(end["received_power"], bool(published))
            self.assertFalse(end["scan_sent"])
        else:
            with self.assertRaisesRegex(r.lib["TrialStop"], stop):
                r.run()
        self.assertTrue(r.service.closed)
        self.assertFalse(r.area.exists())
        self.assertEqual(r.txn, r.closes)
        self.assertLessEqual(r.txn, 27)
        self.assertNotIn("scan", r.queries)
        self.assertEqual(len(r.snapshots), published)
        self.assertEqual(r.rows("status"), [dict(phase="status", published=published,
                                                drawn=drawn, cleared=True)])
        self.assertEqual(len(r.rows("pr_final")), 1)
        self.assertLess(r.sec, 405)

    def test_pinned_entry_and_original_limits(self):
        self.assertEqual(hashlib.sha256(POWER["DWELL"].encode()).hexdigest(), BUNDLE["DWELL_SHA"])
        with patch.dict(BUNDLE["POWER"], {"dwell_library": lambda: POWER["DWELL"] + "\n"}):
            with self.assertRaises(ValueError):
                BUNDLE["status_library"]()
        self.assertLess(len(shlex.join(["python3", "-IB", "-c", LIB]).encode()), 120000)
        self.assertEqual(LIB.count("StatusTrial(handles, started, service).run()"), 1)
        self.assertIn("ram_managed(*tree)", LIB)
        self.assertIn("self.txn < 27", LIB)
        self.assertIn("answers <= sent <= 27", LIB)
        self.assertIn('self.paired_mode((62, 5), ("online",))', LIB)
        env = {}
        exec(LIB, env)
        self.assertEqual((env["STATUS_RUN"], env["STATUS_OWNER"], env["PR_LIMIT"]), ("/run", (0, 0), 405))
        self.assertEqual(env["RADIO_MODULES"]["alioth_ipcr.ko"], BUNDLE["POWER"]["IPCR"])
        r = StatusReplay(self.root)
        with self.assertRaisesRegex(r.lib["TrialStop"], "status_no_scan"):
            r.trial.query("scan")
        self.assertFalse(r.queries)

    def test_two_fresh_serving_observations_bounded_waits_and_drawn_hints(self):
        user = self.root / "user/1000"
        user.mkdir(parents=True)
        r = StatusReplay(self.root)

        def visible(area, seq, stamp, registration, rsrp):
            r.capture(area, seq, stamp, registration, rsrp)
            level = (4, 1)[seq - 1]
            (user / f"alioth-x55-drawn-{seq}-{stamp}-{level}").mkdir()
            # Exercise file service during each visible interval.
            r.requests.append(b"\1\0\2" + POWER["RAM"]["CHECK"])

        r.lib["status_publish"] = visible
        self.verify(r, 2, 2)
        self.assertEqual(r.queries, (POWER["PAIR"] + ["serving", "lower"] +
                                     POWER["PAIR"] + ["serving", "enable"] +
                                     POWER["PAIR"] + ["serving", "signal", "serving", "signal", "strength"]))
        self.assertEqual((r.txn, r.answers), (27, 27))
        self.assertGreaterEqual(r.sent_at[16] - r.sent_at[15], 62)
        self.assertGreaterEqual(r.sent_at[24] - r.snapshots[0][0], 8)
        self.assertGreaterEqual(r.sec - r.snapshots[1][0], 8)
        self.assertFalse(r.requests)
        for i, (reg, rsrp) in enumerate((("searching", -78), ("not_registered", -107))):
            stamp = (r.stamps[i] // 1_000_000) // 10 * 10
            line = f"X55v1 {i + 1} {stamp} no-sim {reg} lte {rsrp}\n".encode("ascii")
            self.assertEqual(r.snapshots[i][1], line)
            self.assertNotIn(str(stamp), json.dumps(r.log))
        self.assertNotIn("alioth-x55-drawn", json.dumps(r.log))

    def test_status_directory_atomic_replacement_permissions_and_cleanup(self):
        r = StatusReplay(self.root)
        old_umask = os.umask(0o077)
        try:
            with r.lib["status_channel"]({}) as (_, area):
                reading = r.area / "reading"
                self.assertFalse((r.area / "wake").exists())
                r.publish(area, 1, 12340, "searching", -140)
                with reading.open("rb") as old:
                    r.publish(area, 2, 20100, "not_registered", -44)
                    self.assertNotEqual(os.fstat(old.fileno()).st_ino, reading.stat().st_ino)
                    self.assertEqual(old.read(), b"X55v1 1 12340 no-sim searching lte -140\n")
                    self.assertEqual(reading.read_bytes(), b"X55v1 2 20100 no-sim not_registered lte -44\n")
                for path, expected in ((r.area, 0o755), (reading, 0o644)):
                    info = path.stat()
                    self.assertEqual((info.st_uid, info.st_gid), (os.geteuid(), os.getegid()))
                    self.assertEqual(stat.S_IMODE(info.st_mode), expected)
                self.assertFalse((r.area / ".new").exists())
        finally:
            self.assertEqual(os.umask(old_umask), 0o077)
        self.assertFalse(r.area.exists())

    def test_wake_requires_explicit_opt_in_and_is_removed_on_error(self):
        r = StatusReplay(self.root)
        self.assertIs(r.lib["ALLOW_STATUS_WAKE"], False)
        wake = r.area / "wake"
        for option in (False, 1, "true", True):
            with self.subTest(option=option):
                r.lib["ALLOW_STATUS_WAKE"] = option
                with r.lib["status_channel"]({}):
                    self.assertIs(wake.exists(), option is True)
                    if option is True:
                        self.assertEqual(wake.read_bytes(), b"")
                        self.assertEqual(stat.S_IMODE(wake.stat().st_mode), 0o644)
                self.assertFalse(r.area.exists())
        r = StatusReplay(self.root, lost=85)
        r.lib["ALLOW_STATUS_WAKE"] = True

        def visible(*args):
            self.assertTrue((r.area / "wake").is_file())
            r.capture(*args)

        r.lib["status_publish"] = visible
        self.verify(r, 1, stop="mission_lost")
        self.assertFalse(wake.exists())

    def test_invalid_fields_cannot_reach_public_file(self):
        r = StatusReplay(self.root)
        with r.lib["status_channel"]({}) as (_, area):
            for i, bad in enumerate(((True, 0, 3), (1.0, -10, 21, 10**13),
                                     ("registered", "searching\nextra", None),
                                     (-141, -43, -85.0, True, None))):
                for value in bad:
                    args = [1, 12340, "searching", -85]
                    args[i] = value
                    with self.subTest(args=args), self.assertRaisesRegex(r.lib["TrialStop"], "status_fields"):
                        r.publish(area, *args)
                    self.assertFalse((r.area / "reading").exists())

    def test_existing_directory_and_writable_parent_are_rejected(self):
        r = StatusReplay(self.root)
        target = self.root / "elsewhere"
        target.mkdir()
        r.area.symlink_to(target, target_is_directory=True)
        with self.assertRaises(FileExistsError):
            r.run()
        self.assertTrue(r.area.is_symlink())
        self.assertFalse(r.queries)
        self.assertFalse((target / "reading").exists())
        r.area.unlink()
        self.root.chmod(0o777)
        r = StatusReplay(self.root)
        with self.assertRaisesRegex(r.lib["TrialStop"], "status_parent"):
            r.run()
        self.assertFalse(r.queries)
        self.assertFalse(r.area.exists())

    def test_marker_only_checks_exact_directories_without_following_links(self):
        r = StatusReplay(self.root)
        check = r.lib["status_drawn"]
        users = self.root / "user"
        user = users / "1000"
        user.mkdir(parents=True)
        with r.lib["status_channel"]({}) as (run, _):
            for i, dbm in enumerate((-116, -115, -106, -105, -96, -95, -86, -85)):
                level = (i + 1) // 2
                marker = user / f"alioth-x55-drawn-2-120-{level}"
                marker.mkdir()
                self.assertTrue(check(run, 2, 120, dbm))
                self.assertFalse(check(run, 1, 120, dbm))
                self.assertFalse(check(run, 2, 130, dbm))
                marker.rmdir()
            marker.touch()
            self.assertFalse(check(run, 2, 120, -85))
            marker.unlink()
            marker.mkdir()
            for path in (marker, user, users):
                target = path.with_suffix(".old")
                path.rename(target)
                path.symlink_to(target, target_is_directory=True)
                self.assertFalse(check(run, 2, 120, -85))
                path.unlink()
                target.rename(path)
            with patch.object(os, "listdir", side_effect=AssertionError), \
                    patch.object(os, "scandir", side_effect=AssertionError), \
                    patch.object(os, "read", side_effect=AssertionError):
                self.assertTrue(check(run, 2, 120, -85))
        # Inaccessible or missing markers never affect hardware decisions.
        self.verify(StatusReplay(self.root), 2)

    def test_no_stale_serving_or_slot_evidence(self):
        for index in (4, 5):
            for name, good, bad, stop in (
                    ("card", POWER["TRAY"]["logical"](), POWER["UNKNOWN"], None),
                    ("physical", physical(1, 1), physical(2, 1), "unexpected_sim"),
                    ("physical", physical(1, 1), physical(0, 1), None),
                    ("mode", None, mode(0, locked=1), None),
                    ("mode", None, mode(0, mask=1), None),
                    ("mode", None, POWER["LOW"], None)):
                with self.subTest(index=index, name=name, bad=bad):
                    samples = POWER["MODES"].copy() if name == "mode" else [good] * 6
                    samples[index] = bad
                    r = StatusReplay(self.root, **{name: samples})
                    self.verify(r, 0, stop=stop)
                    self.assertNotIn("signal", r.queries)
        for index in (2, 3):
            for bad in (None, 69, POWER["SEARCHING"], POWER["REGISTERED"], field(1, bytes([3, 0, 0, 0, 1, 8]))):
                with self.subTest(serving=bad, index=index):
                    replies = SERVING.copy()
                    replies[index] = bad
                    r = StatusReplay(self.root, serving=replies)
                    stop = "unexpected_registration" if bad == POWER["REGISTERED"] else None
                    self.verify(r, index - 2, stop=stop)
                    self.assertEqual(r.queries[-1], "serving")

    def test_signal_errors_missing_rsrp_and_cross_check_never_retry(self):
        for bad in (None, 74, 69, b"", signal(-141), signal(-43), field(0x17, struct.pack("<hh", -70, 3))):
            for index in (0, 1):
                with self.subTest(reply=bad, index=index):
                    r = StatusReplay(self.root, signal=[signal(-78)] * index + [bad])
                    self.verify(r, index)
                    self.assertEqual(r.queries[-1], "signal")
                    self.assertEqual(r.queries.count("signal"), index + 1)
        for bad in (None, 69, 74, b"", field(1, struct.pack("<bB", -52, 4))):
            with self.subTest(strength=bad):
                r = StatusReplay(self.root, strength=bad)
                self.verify(r, 1)
                self.assertEqual(r.queries.count("strength"), 1)
                self.assertEqual(r.txn, 27)
        r = StatusReplay(self.root, signal=[signal(-78), field(20, bytes(3))])
        self.verify(r, 1, stop="qmi_format")

    def test_disconnect_in_either_visible_interval_clears_the_reading(self):
        for at, count in ((85, 1), (93, 2)):
            for key, reason in (("unplug", "supply"), ("lost", "mission_lost"), ("drop", "control_lost")):
                with self.subTest(at=at, cause=key):
                    r = StatusReplay(self.root, **{key: at})
                    if key == "drop":
                        r.lib["radio_status"] = lambda: r.link() if r.sec < at else {}
                    self.verify(r, count, stop=reason)
                    self.assertTrue(at <= r.sec < at + 0.13)

    def test_failed_atomic_update_removes_old_reading_and_temporary_file(self):
        r = StatusReplay(self.root)
        replace = os.replace

        def fail_second(*args, **kwargs):
            if r.snapshots:
                raise OSError("synthetic write failure")
            return replace(*args, **kwargs)

        with patch.object(os, "replace", fail_second), self.assertRaisesRegex(OSError, "synthetic"):
            r.run()
        self.assertTrue(r.service.closed)
        self.assertFalse(r.area.exists())
        self.assertEqual(r.rows("status"), [dict(phase="status", published=1, drawn=0, cleared=True)])


if __name__ == "__main__":
    unittest.main()
