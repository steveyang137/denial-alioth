"""Cross-check redacted, ordinary-kernel observations without connecting to a device."""
import hashlib
import json
from pathlib import Path
import runpy
import unittest


ROOT = Path(__file__).resolve().parents[1]
LIVE = ROOT / "cellular/live"
BUNDLE = runpy.run_path(str(LIVE / "bundle.py"))
RECORD = json.loads((ROOT / "tests/fixtures/k40-x55-live.json").read_text())
FIRST, SECOND = RECORD["pilots"]
BOOT = RECORD["ordinary_boot"]


def digest(data):
    return hashlib.sha256(data).hexdigest()


class LiveRecord(unittest.TestCase):
    def test_production_service_is_the_one_tested(self):
        sums = {path: sha for sha, path in (row.split() for row in
                (ROOT / "metadata/alioth-candidates.sha256").read_text().splitlines()
                if row and not row.startswith("#"))}
        source = BUNDLE["library"]()
        runtime = {}
        exec(compile(source, "live-service", "exec"), runtime)
        script = source + '\nif __name__ == "__main__":\n    sys.exit(live_entry())\n'
        self.assertEqual(digest(script.encode()), BOOT["service_sha256"])
        self.assertEqual(SECOND["service_sha256"], BOOT["service_sha256"])
        self.assertNotEqual(FIRST["service_sha256"], SECOND["service_sha256"])
        self.assertEqual(sums["out/alioth-x55-service-v1/service.py"], BOOT["service_sha256"])
        unit = "alioth-x55-live.service"
        self.assertEqual(digest((LIVE / unit).read_bytes()), BOOT["unit_sha256"])
        self.assertEqual(sums["out/alioth-x55-service-v1/" + unit], BOOT["unit_sha256"])
        for trial in (FIRST, SECOND, BOOT):
            self.assertEqual(trial["modules_sums_sha256"], BUNDLE["LOCK"])
        self.assertEqual(sums["out/alioth-x55-live-v1/SHA256SUMS"], BUNDLE["LOCK"])
        for module, sha in runtime["LIVE_MODULES"].items():
            self.assertEqual(sums["out/alioth-x55-live-v1/" + module], sha)
        self.assertRegex(BOOT["shell_aot_sha256"], r"\A[0-9a-f]{64}\Z")

    def test_stop_and_restore_before_permanent_install(self):
        self.assertIn("failed_pci_slot", FIRST["events"])
        self.assertNotIn("sealed", FIRST["events"])
        self.assertNotIn("amss", FIRST["events"])
        for trial in (FIRST, SECOND):
            state = trial["after_stop"]
            for key in ("fault", "vectors", "generic_users", "generic_bindings"):
                self.assertEqual(state[key], 0)
            for key in ("bound", "mhi_net", "private_mount"):
                self.assertIs(state[key], False)
            self.assertIs(state["search_path_restored"], True)
            self.assertEqual(trial["after_reboot"], {
                "power4": True, "slot": "b", "pcie2": "disabled", "domain2_devices": 0,
                "board_module": False, "pilot_files": False, "daily_service_installed": False,
            })
        events = SECOND["events"]
        self.assertEqual([ev.split()[0] for ev in events if not ev.startswith("progress ")],
                         ["verified", "generic_idle", "pcie", "sealed", "controller_bhi", "amss",
                          "first_signal", "longest_gap", "erased", "withdrawn",
                          "pilot_complete", "clean"])
        self.assertEqual(events[0], "verified pilot=1")
        fields = {e.split(" ")[0]: int(e.split("=")[1]) for e in events if "=" in e}
        count, gap = fields["withdrawn"], fields["longest_gap"]
        self.assertGreaterEqual(count, 24)
        self.assertLess(gap, 12000)
        self.assertLessEqual(-140, fields["first_signal"])
        self.assertLessEqual(fields["first_signal"], -44)
        self.assertEqual([e for e in events if e.startswith("progress ")],
                         [f"progress readings={i}" for i in range(12, count + 1, 12)])
        # Intervals include the tail from the final reading to the 180 s stop.
        self.assertGreaterEqual(count * gap, 180000)

    def test_boot_provenance_and_order(self):
        self.assertIs(BOOT["power4"], True)
        self.assertEqual(BOOT["slot"], "b")
        self.assertIs(BOOT["trial"], False)
        self.assertIs(BOOT["enabled"], True)
        self.assertIs(BOOT["active"], True)
        self.assertEqual(BOOT["restarts"], 0)
        self.assertEqual((BOOT["autologin"], BOOT["mapped_ui"], BOOT["compositor"], BOOT["fallback"]),
                         ("live", "live", "pattern", "signal"))
        stages = BOOT["monotonic_ms"]
        times = [stages[k] for k in ("verified", "generic_idle", "pcie", "sealed", "amss", "first_signal")]
        self.assertEqual(times, sorted(times))
        self.assertGreater(times[0], 0)
        self.assertGreaterEqual(stages["first_signal"] - stages["amss"], 62000 + 5000)
        self.assertEqual(BOOT["board"], {
            "phase": 5, "fault": 0, "vectors": 4, "dedicated": True, "generic_users": 0,
            "generic_bindings": 0, "iommu": "DMA", "mhi_net": False, "search_path_restored": True,
        })

    def test_fresh_samples_and_round_trip_counts(self):
        interval = BOOT["interval"]
        steps = interval["to"] - interval["from"]
        self.assertGreaterEqual(steps, 30)
        self.assertTrue(5000 <= interval["min_ms"] <= interval["median_ms"] <= interval["max_ms"] < 12000)
        self.assertTrue(steps * interval["min_ms"] <= interval["span_ms"] <= steps * interval["max_ms"])
        self.assertTrue(-140 <= interval["rsrp_dbm"][0] <= interval["rsrp_dbm"][1] <= -44)
        self.assertTrue(50 <= interval["battery_decic"][0] <= interval["battery_decic"][1] < 400)
        last = 0
        for pair in BOOT["fresh_pairs"]:
            self.assertTrue(last < pair["from"] < pair["to"] < interval["from"])
            self.assertTrue(-140 <= pair["rsrp_dbm"] <= -44)
            last = pair["to"]
        t = {}
        exec(BUNDLE["library"](), t)
        cycle = t["_LiveMonitor"].READS
        self.assertEqual(cycle, ("card", "physical", "mode", "serving", "signal"))
        counters = BOOT["counters"]
        self.assertGreaterEqual(len(counters), 6)
        self.assertGreater(counters[0]["sequence"], interval["to"])
        for i, row in enumerate(counters):
            self.assertEqual(row["sequence"], counters[0]["sequence"] + i)
            self.assertEqual(row["answers"], row["sent"])
            self.assertEqual(row["sent"], counters[0]["sent"] + i * len(cycle))
            self.assertTrue(-140 <= row["rsrp_dbm"] <= -44)
        idle = BOOT["idle_sample"]
        seconds = idle["end_s"] - idle["start_s"]
        self.assertGreaterEqual(seconds, 60)
        self.assertAlmostEqual(100 * idle["cpu_delta_ns"] / (seconds * 10**9),
                               idle["cpu_percent_single_core"], delta=0.05)
        self.assertTrue(0 < idle["memory_bytes"][0] <= idle["memory_bytes"][1])
        self.assertEqual(idle["max_swap_bytes"], 0)
        self.assertEqual(idle["service_restarts"], 0)
        self.assertTrue(counters[-1]["sequence"] < idle["sequence"][0] < idle["sequence"][1])

    def test_hour_and_locked_display_resume(self):
        """UI consumption is independent of the service check and of physical pixels."""
        hour = BOOT["after_hour"]
        self.assertGreaterEqual(hour["uptime_s"][0], 3600)
        self.assertEqual(hour["service_restarts"], 0)
        self.assertEqual(hour["max_swap_bytes"], 0)
        a = BOOT["idle_sample"]["sequence"][-1]
        for now, seq, dbm in zip(hour["uptime_s"], hour["sequence"], hour["rsrp_dbm"], strict=True):
            self.assertGreater(now, BOOT["idle_sample"]["end_s"])
            self.assertGreater(seq, a)
            self.assertTrue(-140 <= dbm <= -44)
            a = seq
        screen = BOOT["screen"]
        self.assertIs(screen["paint_receipts"], False)
        self.assertIs(screen["independent_read_seen_in_first_window"], False)
        self.assertIs(screen["subsequent_check_dpms_on"], False)
        wake = screen["single_wake"]
        self.assertIs(wake["before_dpms_on"], False)
        self.assertIs(wake["active_and_locked"], True)
        self.assertIs(wake["after_dpms_on"], True)
        self.assertIs(wake["still_locked"], True)
        self.assertIs(wake["reader_matches_mapped_live_ui"], True)
        self.assertGreaterEqual(wake["threshold_distinct_files_read"], 2)
        pair = wake["post_readback"]
        self.assertTrue(a < pair["from"] < pair["to"])
        self.assertTrue(-140 <= pair["rsrp_dbm"] <= -44)
        self.assertIs(screen["after_timeout"]["dpms_on"], False)
        self.assertIs(screen["after_timeout"]["active_and_locked"], True)
        self.assertIs(screen["after_timeout"]["reading_present"], True)


if __name__ == "__main__":
    unittest.main()
