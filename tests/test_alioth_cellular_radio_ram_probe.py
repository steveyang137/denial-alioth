"""Synthetic no-SIM trials with the new file service and locked predecessor."""
from pathlib import Path
import hashlib
import json
import runpy
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
RADIO = ROOT / "cellular/radio"
BUNDLE = runpy.run_path(str(RADIO / "bundle_ram.py"))
LIB = BUNDLE["ram_library"]()
OLD = runpy.run_path(str(Path(__file__).with_name("test_alioth_cellular_radio_tray_probe.py")))
CLEAR = " ".join(["0"] * 15) + "\n"
TEMP = b"/readwrite/mcfg.tmp\0octet\0"
CHECK = b"/readwrite/server_check.txt\0octet\0"
OFFLINE, ONLINE = OLD["OFFLINE"], OLD["ONLINE"]


class MemoryReplay(OLD["TrayReplay"]):
    def __init__(self, **options):
        super().__init__(library=LIB, **options)
        self.lib["status"] = self.counters
        self.service = self.lib["RamService"](None, self.dataset)
        self.trial = self.lib["RamTrial"]([], 0, self.service)
        self.arrived = []

    def receive(self):
        incoming = super().receive()
        if incoming:
            self.arrived.append(incoming[1:])
        return incoming

    def counters(self, path):
        assert path == self.lib["RAM_STATS"]
        row = []
        for code in (1, 2):
            group = [p[2:] for p in self.arrived if p[:2] == bytes([0, code])]
            row += [len(group)] * 3 + [0, group.count(TEMP), group.count(CHECK)]
        row += [0, 2 if self.sec >= 4 else 0, int(bool(self.arrived))]
        return " ".join(map(str, row)) + "\n"


class MemoryTrial(unittest.TestCase):
    def test_previous_timing_and_radio_gates_unchanged(self):
        early = BUNDLE["TRAY"]["settled_library"]()
        self.assertEqual(hashlib.sha256(early.encode()).hexdigest(), BUNDLE["PREVIOUS"])
        self.assertEqual(LIB.count("def pr_once("), 1)
        self.assertEqual(LIB.count("ram_protect()\n    with "), 2)
        self.assertIn("with watch(directory) as handles, ram_managed(*tree) as service:", LIB)
        self.assertIn("RamTrial(handles, started, service).run()", LIB)
        self.assertNotIn("closing(PrService", LIB)
        r = MemoryReplay()
        self.assertEqual([k for k in vars(r.lib["RamTrial"]) if not k.startswith("__")], ["summary"])
        for method in ("run", "query", "registration", "inspect_slots", "power_readings"):
            self.assertIs(getattr(r.lib["RamTrial"], method), getattr(r.lib["TrayTrial"], method))
        expected = {Path(name).name: digest for digest, name in (l.split() for l in
                    (ROOT / "metadata/alioth-candidates.sha256").read_text().splitlines())
                    if name.startswith("out/alioth-x55-radio-ram-v1/") and name.endswith(".ko")}
        self.assertEqual(r.lib["RADIO_MODULES"], expected)
        self.assertEqual(expected["alioth_ipcr.ko"], BUNDLE["IPCR"])

    def test_denial_or_loss_of_protection_stops_the_trial(self):
        r = MemoryReplay()
        libc = Mock()
        for result in ([1], [0, 1], [0, 0]):
            protect = Mock()
            libc.prctl = Mock(side_effect=result)
            with patch.dict(r.lib, {"pr_protect": protect, "ctypes": Mock(CDLL=Mock(return_value=libc))}):
                if result == [0, 0]:
                    r.lib["ram_protect"]()
                else:
                    with self.assertRaisesRegex(r.lib["TrialStop"], "memory_dump"):
                        r.lib["ram_protect"]()
            protect.assert_called_once_with()
        with patch.dict(r.lib, {"pr_protect": Mock(side_effect=r.lib["TrialStop"]("memory_lock"))}):
            with self.assertRaisesRegex(r.lib["TrialStop"], "memory_lock"):
                r.lib["ram_protect"]()

    def test_synthetic_file_activity_does_not_change_qmi_decisions(self):
        for opts in (dict(enable=52, mode=OFFLINE), dict(enable=None),
                     dict(mode=ONLINE), dict(scan_delay=299.9),
                     dict(physical=OLD["physical"](0, 1)), dict(card=OLD["UNKNOWN"]),
                     dict(mode=OLD["mode"](3, locked=1)), dict(serving=74)):
            with self.subTest(opts=opts):
                prev = OLD["TrayReplay"](library=BUNDLE["TRAY"]["settled_library"](), **opts)
                r = MemoryReplay(**opts)
                private = b"SYNTHETIC-BLOCK"
                for name in (TEMP, CHECK):
                    r.requests += [b"\1\0\2" + name, b"\1\0\3\0\1" + private,
                                   b"\1\0\1" + name, b"\1\0\4\0\1"]
                r.requests += [b"\1\0\2/other\0octet\0",
                               b"\1\0\1/readonly/firmware/image/modem_pr/so/example.mbn\0octet\0",
                               b"\1\0\4\0\1"]
                end = r.run()
                self.assertEqual(prev.run(), end)
                self.assertEqual(prev.queries, r.queries)
                self.assertGreaterEqual(r.rows("card")[0]["ms"], 45000)
                self.assertLessEqual(r.queries.count("enable"), 1)
                self.assertLessEqual(r.queries.count("scan"), 1)
                self.assertEqual(r.packets.count((1, b"\0\3\0\1" + private)), 2)
                self.assertEqual(r.reads, ["so/example.mbn"])
                final, = r.rows("pr_final")
                self.assertEqual((final["rrq_in"], final["wrq_in"], final["ram_check_read"],
                                  final["ram_mcfg_written"], final["ram_denied"], final["data_bytes"]),
                                 (3, 3, 1, 1, 1, 11))
                self.assertEqual((final["hello_source"], final["file_source"]), ("other", "same"))
                self.assertTrue(r.service.closed)
                for obj in r.service.objects.values():
                    self.assertFalse(any(obj.buffer))
                for secret in ("readwrite", "SYNTHETIC", "example.mbn", "SECRET", "PUBLIC-DATA"):
                    self.assertNotIn(secret, json.dumps(r.log))

    def test_unplug_or_lost_mission_before_sampling_clears_both(self):
        for key in ("lost", "unplug"):
            r = MemoryReplay(**{key: 38})
            r.requests += [b"\1\0\2" + TEMP, b"\1\0\3\0\1A", b"\2\0\2" + CHECK, b"\2\0\3\0\1B"]
            with self.assertRaises(r.lib["TrialStop"]):
                r.run()
            self.assertFalse(r.queries)
            self.assertTrue(r.service.closed)
            for obj in r.service.objects.values():
                self.assertIsNone(obj.size)
                self.assertFalse(any(obj.buffer))

    def test_context_cleanup_including_abort_and_residual_state(self):
        r = MemoryReplay()
        with self.assertRaisesRegex(RuntimeError, "synthetic"):
            with r.lib["ram_managed"](None, {}) as service:
                service.handle(1, b"\0\2" + TEMP, 0)
                service.handle(1, b"\0\3\0\1hello", 0)
                service.handle(2, b"\0\2" + CHECK, 0)
                service.handle(2, b"\0\3\0\1" + bytes([1]) * 512, 0)
                raise RuntimeError("synthetic")
        self.assertTrue(service.closed)
        self.assertEqual(r.log, [dict(phase="ram_clear", buffers_zero=True)])
        self.assertTrue(all(not any(o.buffer) for o in service.objects.values()))
        r.arrived.append(b"\0\1" + TEMP)
        with self.assertRaisesRegex(r.lib["TrialStop"], "prior_file_session"):
            with r.lib["ram_managed"](None, {}):
                self.fail("must start empty")

    def test_stats_reject_wrong_shape_inconsistent_counts_or_private_fields(self):
        r = MemoryReplay()
        for value in ("", CLEAR * 2, CLEAR[:-1], "1.2 " + CLEAR[2:], "1 " + CLEAR, CLEAR + "/private",
                      "4294967296" + CLEAR[1:], "0 1" + CLEAR[3:], "1 1 1 1" + CLEAR[7:],
                      "2 2 1 0 2 1" + CLEAR[11:], "65 65" + CLEAR[3:], CLEAR[:-2] + "5\n",
                      "0 " * 12 + "1 0 0\n"):
            with patch.dict(r.lib, {"status": lambda _: value}):
                with self.assertRaisesRegex(r.lib["TrialStop"], "stats_"):
                    r.lib["ram_stats"]()
                self.assertFalse(r.log)
        with patch.dict(r.lib, {"status": lambda _: "10 9 4 1 2 1 6 6 4 0 1 0 1 3 4\n"}):
            result = r.lib["ram_stats"]()
            self.assertEqual((result["rrq_pending"], result["wrq_pending"]), (4, 2))
            self.assertEqual((result["hello_source"], result["file_source"]), ("multiple", "unknown"))


if __name__ == "__main__":
    unittest.main()
