"""Compare the K40 RAM trials using only their redacted summaries."""
from collections import Counter
import hashlib
import json
from pathlib import Path
import runpy
import unittest


ROOT = Path(__file__).resolve().parents[1]
RADIO = ROOT / "cellular/radio"
FIXTURES = ROOT / "tests/fixtures"
LIBRARIES = {
    "radio": ("bundle.py", "radio_library"),
    "radio-pr": ("bundle_pr.py", "pr_library"),
    "radio-iid3": ("bundle_iid3.py", "iid3_library"),
    "radio-tray": ("bundle_tray.py", "tray_library"),
    "radio-settle": ("bundle_tray.py", "settled_library"),
    "radio-ram": ("bundle_ram.py", "ram_library"),
    "radio-flow": ("bundle_flow.py", "flow_library"),
    "radio-power": ("bundle_power.py", "power_library"),
    "radio-dwell": ("bundle_power.py", "dwell_library"),
    "radio-status": ("bundle_status.py", "status_library"),
}
TRAY_RUNS = {"radio-tray", "radio-settle"}
POWER_RUNS = {"radio-power", "radio-dwell", "radio-status"}
RECORDS = {
    name: json.loads((FIXTURES / f"k40-x55-{name}.json").read_text())
    for name in LIBRARIES
}
QUERIED = {name: r for name, r in RECORDS.items() if name != "radio-ram"}
BEFORE_POWER = {name: r for name, r in QUERIED.items() if name not in POWER_RUNS}


def phases(record, phase):
    return [row for row in record["reports"] if row["phase"] == phase]


class RadioRecords(unittest.TestCase):
    def test_precise_library_and_release_inputs(self):
        locks = {name: sha for sha, name in (line.split() for line in
                 (ROOT / "metadata/alioth-candidates.sha256").read_text().splitlines())}
        start = json.loads((FIXTURES / "k40-x55-start.json").read_text())
        for name, record in RECORDS.items():
            filename, function = LIBRARIES[name]
            library = runpy.run_path(str(RADIO / filename))
            code = library[function]()
            phone = {}
            exec(compile(code, name, "exec"), phone)
            self.assertEqual(hashlib.sha256(code.encode()).hexdigest(), record["trial_library_sha256"])
            self.assertEqual(phone["BOOT_SUM"], record["boot_b_before_and_after_sha256"])
            self.assertEqual(phone["OEM_SET"], record["oem_set_sha256"])
            self.assertEqual(phone["RADIO_MODULES"], record["modules_sha256"])
            self.assertEqual(record["ram_image_sha256"], start["ram_image_sha256"])
            group = "radio-power" if name in POWER_RUNS else {"radio-settle": "radio-tray"}.get(name, name)
            for module, digest in record["modules_sha256"].items():
                self.assertEqual(locks[f"out/alioth-x55-{group}-v1/{module}"], digest)
            if name != "radio":
                self.assertEqual(record["pr_set_sha256"], phone["PR_SET_SHA256"])
                checked, = phases(record, "pr_verified")
                self.assertEqual((checked["files"], checked["total_bytes"]),
                                 (phone["PR_COUNT"], phone["PR_BYTES"]))

    def test_each_boot_and_return_to_daily(self):
        for name, record in RECORDS.items():
            rows = record["reports"]
            self.assertTrue(record["slot_b"] and record["sim_removed_by_owner"])
            self.assertFalse(record["network_channels"] or record["system_qrtr"])
            self.assertEqual([r["utc"] for r in rows], sorted(r["utc"] for r in rows))
            self.assertLess(rows[0]["utc"], record["ram_boot_utc"])
            self.assertLess(record["ram_boot_utc"], rows[1]["utc"])
            expected = ["before", "modules_in_ram", "gates", "sealed", "opt_in", "probe",
                        "mission", "skipped", "finished", "clean", "return", "daily"]
            sequence = set(expected) | {"stop", "ram_clear"}
            if name == "radio-ram":
                expected = expected[:6] + ["ram_clear", "stop", "return", "daily"]
            if name in POWER_RUNS:
                expected.remove("skipped")
            if name in POWER_RUNS or name == "radio-flow":
                expected.insert(expected.index("clean"), "ram_clear")
            if "ram_clear" in expected:
                self.assertEqual([r["buffers_zero"] for r in phases(record, "ram_clear")], [True])
            self.assertEqual([r["phase"] for r in rows if r["phase"] in sequence], expected)
            self.assertTrue(rows[0]["recovery"] and rows[0]["OEM_verified"])
            sealed, = phases(record, "sealed")
            self.assertEqual((sealed["oem_count"], sealed["private_count"]), (13, 4))
            self.assertTrue(rows[-2]["path_restored"] and rows[-2]["ram_removed"])
            for field in ("recovery", "pcie2_disabled", "slot_b", "no_ipcr"):
                self.assertIs(rows[-1][field], True)
            for row in rows:
                if "charge" in row:
                    self.assertTrue(row["usb"] and 40 <= row["charge"] <= 100)
                    self.assertTrue(50 <= row["temp_decic"] < 400)

    def test_queries_follow_both_mission_and_service_discovery(self):
        for name, record in QUERIED.items():
            mission, = phases(record, "mission")
            self.assertTrue(mission["runtime_bound"] and mission["ipcr_bound"])
            self.assertEqual(mission["events"], ["sbl", "amss"])
            self.assertEqual((mission["cached"], mission["driver"]), ("amss", "amss"))
            self.assertEqual(mission["ended"], mission["requested"])
            self.assertEqual(mission["ended"], [6, 8, 16, 17, 20, 23, 25, 29, 33, 34, 40, 41])
            self.assertGreaterEqual(mission["stable_ms"], 2000)
            services = phases(record, "ipcr")
            ready = next(r for r in services if r["services"] == 7 and r["target"] == 1)
            timings = {"radio": (34633, 61), "radio-pr": (34597, 61),
                       "radio-iid3": (3650, 61), "radio-tray": (3578, 52),
                       "radio-settle": (3607, 52), "radio-flow": (4043, 61),
                       "radio-power": (4028, 59), "radio-dwell": (4024, 58), "radio-status": (3987, 52)}
            self.assertEqual((ready["ms"], ready["announcements"]), timings[name])
            self.assertEqual((ready["sent"], ready["hello"]), (0, 2))
            first = phases(record, "card")[0]["ms"]
            self.assertLess(mission["ms"], first)
            self.assertGreaterEqual(first - ready["ms"], 1000)
            # With raw IID 3, the services appeared before the stability timer expired.
            self.assertEqual(mission["ms"] > ready["ms"],
                             name in TRAY_RUNS | POWER_RUNS | {"radio-iid3", "radio-flow"})

    def test_transactions_have_replies_even_when_information_is_unavailable(self):
        for name, record in BEFORE_POWER.items():
            queries = [r for r in record["reports"] if "txn" in r]
            expected = {"card": 5, "mode": 5, "serving": 2, "signal": 2, "strength": 2}
            if name != "radio":
                expected["physical"] = 5
            if name in TRAY_RUNS:
                expected.update(card=4, physical=4, mode=4, enable=1)
            self.assertEqual(Counter(r["phase"] for r in queries), expected)
            self.assertEqual([q["txn"] for q in queries], list(range(1, len(queries) + 1)))
            end, = phases(record, "finished")
            for last in (end, phases(record, "ipcr")[-1]):
                self.assertEqual((last["sent"], last["answers"]), (len(queries), len(queries)))
            for q in queries:
                if q["phase"] == "signal":
                    self.assertEqual((q["result"], q["error"]), ("qmi_error", 74))
                elif q["phase"] == "enable":
                    self.assertEqual((q["result"], q["error"]), ("qmi_error", 52))
                else:
                    self.assertEqual(q["result"], "ok")
            flow = name == "radio-flow"
            for q in phases(record, "mode"):
                self.assertEqual(q["mode"], "shutting_down" if flow else "offline")
                self.assertFalse({"hardware_restricted", "offline_reason", "reason_bits_set"} & q.keys())
            for q in phases(record, "serving"):
                missing = "unreported" if flow or name in TRAY_RUNS else "none"
                self.assertEqual(q["registration"], "searching" if flow else "not_registered")
                self.assertEqual(q["radios"], missing)
            for q in phases(record, "strength"):
                self.assertEqual(q["readings"], 0)
            self.assertFalse(end["received_power"])

    def test_physical_and_logical_slot_observations_are_independent(self):
        for name, record in QUERIED.items():
            for number, q in enumerate(phases(record, "card")):
                unknown = name == "radio-iid3" and number == 0
                state = "unknown" if unknown else "error"
                self.assertEqual((q["reported"], q["card0"], q["card1"]), (2, state, state))
                reason = None if unknown or name == "radio" else "no_atr"
                self.assertEqual((q.get("card0_reason"), q.get("card1_reason")), (reason, reason))
            for number, q in enumerate(phases(record, "physical")):
                state = "unknown" if name == "radio-iid3" and number == 0 else "absent"
                self.assertEqual((q["reported"], q["card0"], q["card1"]), (2, state, state))
            if name in POWER_RUNS:
                self.assertFalse(phases(record, "skipped"))
                continue
            skipped, = phases(record, "skipped")
            attempt = name in TRAY_RUNS
            self.assertEqual((skipped["kind"], skipped["reason"]),
                             ("scan", "enable_failed" if attempt else "unconfirmed_empty"))
            end, = phases(record, "finished")
            self.assertIs(end["empty_confirmed"], attempt)
            self.assertIs(end.get("enable_sent", False), attempt)
            self.assertEqual(len(phases(record, "enable")), int(attempt))
            self.assertFalse(phases(record, "scan") or end["scan_sent"])

    def test_early_enable_device_not_ready_with_fresh_empty_slots(self):
        record = RECORDS["radio-tray"]
        old = RECORDS["radio-iid3"]
        self.assertEqual(record["ram_image_sha256"], old["ram_image_sha256"])
        changed = [k for k, v in old["modules_sha256"].items() if record["modules_sha256"][k] != v]
        self.assertEqual(changed, ["alioth_ipcr.ko"])
        txns = [r for r in record["reports"] if "txn" in r]
        group = ["card", "physical", "mode"]
        self.assertEqual([r["phase"] for r in txns],
                         group * 2 + ["serving", "enable"] + group * 2 +
                         ["signal", "strength", "serving", "signal", "strength"])
        for card in phases(record, "card"):
            self.assertIs(card["compatible"], True)
        self.assertGreaterEqual(txns[3]["ms"] - txns[2]["ms"], 2000)
        self.assertGreaterEqual(txns[0]["ms"] - phases(record, "mission")[0]["ms"], 3000)
        self.assertEqual((txns[7]["ms"], txns[7]["error"]), (9728, 52))
        last = phases(record, "pr")[-1]
        self.assertEqual((last["ms"], last["denied"]), (12560, 15))
        final, = phases(record, "pr_final")
        self.assertEqual((final["denied"], final["rrq"], final["data_bytes"]), (15, 0, 0))
        self.assertGreater(last["ms"], txns[7]["ms"])

    def test_later_sampling_preserves_each_command_outcome(self):
        early, late = RECORDS["radio-tray"], RECORDS["radio-settle"]
        for key in early.keys() - {"ram_boot_utc", "trial_library_sha256", "reports"}:
            self.assertEqual(early[key], late[key])
        self.assertNotEqual(early["trial_library_sha256"], late["trial_library_sha256"])
        def decisions(record):
            return [{k: v for k, v in r.items() if k not in ("utc", "ms", "charge", "temp_decic")}
                    for r in record["reports"] if "txn" in r or r["phase"] in ("skipped", "finished")]
        self.assertEqual(decisions(late), decisions(early))
        self.assertEqual(phases(late, "card")[0]["ms"], 45106)
        self.assertGreaterEqual(phases(late, "card")[1]["ms"] - phases(late, "mode")[0]["ms"], 2000)
        enable, = phases(late, "enable")
        self.assertEqual((enable["ms"], enable["txn"], enable["error"]), (47690, 8, 52))
        self.assertEqual(phases(late, "mode")[-1]["ms"], 55217)
        self.assertEqual([q["denied"] for q in phases(late, "pr")], [0, 1, 14, 15, 16, 17])
        final, = phases(late, "pr_final")
        self.assertEqual((final["denied"], final["rrq"], final["data_bytes"]), (17, 0, 0))

    def test_ram_file_exchange_stopped_before_radio_commands(self):
        r = RECORDS["radio-ram"]
        first = next(s for s in phases(r, "transfer") if s["amss"])
        self.assertEqual((first["ms"], first["driver"], first["cached"]), (2508, "amss", "amss"))
        self.assertTrue(first["ipcr_bound"] and first["runtime_bound"])
        self.assertEqual(first["events"], ["sbl", "amss"])
        self.assertEqual(first["requested"], first["ended"])
        self.assertFalse(any("txn" in row for row in r["reports"]))
        self.assertTrue(phases(r, "ipcr"))
        for ipcr in phases(r, "ipcr"):
            self.assertEqual((ipcr["sent"], ipcr["answers"], ipcr["target"]), (0, 0, 0))
        self.assertEqual([x["reason"] for x in phases(r, "stop")], ["configuration_flow"])
        self.assertEqual([x["buffers_zero"] for x in phases(r, "ram_clear")], [True])
        self.assertEqual([x["phase"] for x in r["reports"][-5:]],
                         ["pr_final", "ram_clear", "stop", "return", "daily"])
        self.assertFalse(any(phases(r, x) for x in ("mission", "enable", "scan", "finished")))

    def test_ram_initial_requests_and_completed_transfers_are_separate(self):
        final, = phases(RECORDS["radio-ram"], "pr_final")
        self.assertEqual(final["ms"], 4361)
        for kind, count in (("rrq", 9), ("wrq", 1)):
            for key in ("in", "queued", "delivered"):
                self.assertEqual(final[kind + "_" + key], count)
            for key in ("pending", "stale", "mcfg"):
                self.assertEqual(final[kind + "_" + key], 0)
        self.assertEqual((final["wrq_check"], final["ram_check_written"]), (1, 1))
        self.assertEqual((final["rrq_check"], final["ram_check_read"], final["foreign"]), (0, 0, 0))
        self.assertEqual((final["rrq"], final["pr_opened"], final["completed"],
                          final["stat_done"], final["active"]), (7, 7, 5, 1, 1))
        self.assertEqual(final["rrq_in"], final["rrq"] + final["ram_denied"])
        self.assertEqual(final["pr_opened"], final["completed"] + final["stat_done"] + final["active"])
        # User-space counters include unsent DATA from the pending batch.
        self.assertEqual((final["data_packets"], final["data_bytes"]), (25, 160214))
        self.assertEqual((final["file_source"], final["hello_source"]), ("unknown", "unknown"))
        self.assertTrue(all(type(v) is int for k, v in final.items()
                            if k not in ("phase", "utc", "file_source", "hello_source")))

    def test_flow_control_confirmations_and_stock_reads(self):
        record = RECORDS["radio-flow"]
        previous = RECORDS["radio-ram"]
        for key in ("oem_set_sha256", "pr_set_sha256", "ram_image_sha256"):
            self.assertEqual(record[key], previous[key])
        self.assertEqual([m for m, sha in record["modules_sha256"].items()
                          if sha != previous["modules_sha256"][m]], ["alioth_ipcr.ko"])
        self.assertEqual(next(s["ms"] for s in phases(record, "transfer") if s["amss"]), 2508)
        early = phases(record, "pr")[1]
        self.assertEqual((early["ms"], early["pr_opened"], early["completed"],
                          early["stat_done"], early["resume_control"]), (4019, 7, 6, 1, 6))
        last, = phases(record, "pr_final")
        for r in phases(record, "pr") + [last]:
            self.assertEqual(r["confirm_requested"], r["resume_control"])
            self.assertEqual(r["tx_blocked"], "none")
            for k in ("resume_direct", "resume_ambiguous", "resume_invalid", "resume_other",
                      "qrtr_waits", "mhi_waits", "lock_waits", "foreign"):
                self.assertEqual(r[k], 0, k)
        self.assertEqual((last["confirm_requested"], last["resume_other_control"]), (6, 4))
        self.assertEqual((last["tx_queued"], last["tx_data_queued"]), (74, 54))
        self.assertEqual((last["data_packets"], last["data_bytes"]), (54, 366010))
        self.assertEqual((last["rrq"], last["pr_opened"], last["completed"], last["stat_done"]),
                         (11, 11, 8, 3))
        self.assertEqual((last["file_source"], last["hello_source"]), ("same", "other"))

    def test_flow_volatile_stat_is_not_a_completed_read(self):
        record = RECORDS["radio-flow"]
        last, = phases(record, "pr_final")
        for op, total in (("rrq", 15), ("wrq", 3)):
            for key in ("in", "queued", "delivered"):
                self.assertEqual(last[op + "_" + key], total)
            self.assertEqual((last[op + "_pending"], last[op + "_stale"]), (0, 0))
            for name in ("mcfg", "check"):
                self.assertEqual(last[op + "_" + name], last["ram_" + name + "_" + op])
        self.assertEqual((last["wrq_check"], last["ram_check_written"], last["rrq_check"]),
                         (1, 1, 0))
        self.assertEqual((last["wrq_mcfg"], last["ram_mcfg_written"], last["rrq_mcfg"]),
                         (2, 1, 2))
        self.assertEqual((last["ram_stat_done"], last["ram_mcfg_read"], last["ram_check_read"]),
                         (1, 0, 0))
        self.assertEqual((last["ram_denied"], last["missing"], last["denied"]), (3, 1, 2))
        self.assertEqual([(r["ms"], r["active"], r["ram_aborted"], r["expired"])
                          for r in phases(record, "pr") if 14000 <= r["ms"] <= 17000],
                         [(14051, 1, 0, 0), (16070, 0, 1, 1)])
        self.assertEqual((last["active"], last["invalid"], last["cancelled"]), (0, 0, 0))

    def test_flow_searching_during_shutdown_is_not_a_scan(self):
        record = RECORDS["radio-flow"]
        self.assertGreaterEqual(phases(record, "card")[0]["ms"], 45000)
        self.assertTrue(all(r["compatible"] for r in phases(record, "card")))
        self.assertEqual([r["ms"] for r in phases(record, "mode")],
                         [45247, 47499, 52748, 55097, 60338])
        self.assertEqual([r["ms"] for r in phases(record, "serving")], [52828, 61609])
        self.assertEqual([r["phase"] for r in record["reports"] if "txn" in r],
                         ["card", "physical", "mode"] * 3 + ["serving"] +
                         ["card", "physical", "mode"] * 2 +
                         ["signal", "strength", "serving", "signal", "strength"])
        self.assertEqual([r["phase"] for r in record["reports"][-6:]],
                         ["finished", "pr_final", "ram_clear", "clean", "return", "daily"])

    def test_power_each_action_follows_two_new_observations_and_registration(self):
        for name in POWER_RUNS:
            r = RECORDS[name]
            queries = [row for row in r["reports"] if "txn" in row]
            self.assertEqual([q["txn"] for q in queries], list(range(1, 28)))
            measure = name == "radio-status"
            for offset, action, mode in ((0, "lower", "shutting_down"),
                                         (8, "enable", "low_power"),
                                         (16, "signal" if measure else "scan", "online")):
                group = queries[offset:offset + 8]
                self.assertEqual([q["phase"] for q in group],
                                 ["card", "physical", "mode"] * 2 + ["serving", action])
                self.assertTrue(all(q["result"] == "ok" for q in group[:-1]))
                self.assertIn(group[6]["registration"], ("not_registered", "searching"))
                for k in (0, 3):
                    self.assertTrue(group[k]["compatible"])
                    self.assertEqual(group[k + 2]["mode"], mode)
                    self.assertFalse(group[k + 2].get("hardware_restricted"))
                    self.assertFalse(group[k + 2].get("reason_bits_set"))
                if action != "scan":
                    self.assertEqual(group[7]["result"], "ok")
            self.assertEqual([q["phase"] for q in queries[-3:]], ["serving", "signal", "strength"])
            end, = phases(r, "finished")
            self.assertTrue(all(end[k] for k in ("lower_sent", "enable_sent", "empty_confirmed")))
            self.assertIs(end["scan_sent"], not measure)
            for row in (end, phases(r, "ipcr")[-1]):
                self.assertEqual((row["sent"], row["answers"]), (27, 27))

    def test_power_mode_is_online_but_the_scan_returned_no_list(self):
        r = RECORDS["radio-power"]
        self.assertEqual(next(q["ms"] for q in phases(r, "transfer") if q["amss"]), 2491)
        self.assertEqual([q["ms"] for q in phases(r, "mode")],
                         [7043, 9093, 11166, 14266, 16453, 21560])
        self.assertEqual([q["registration"] for q in phases(r, "serving")],
                         ["searching", "not_registered", "searching", "searching"])
        self.assertEqual([phases(r, p)[0]["ms"] for p in ("lower", "enable", "scan")],
                         [9112, 14353, 21794])
        scan, = phases(r, "scan")
        self.assertEqual((scan["txn"], scan["result"], scan["error"]), (24, "qmi_error", 70))
        self.assertFalse({"count", "scan_status", "radios"} & scan.keys())
        self.assertEqual(phases(r, "signal")[0]["error"], 74)
        self.assertEqual(phases(r, "strength")[0]["readings"], 0)
        self.assertFalse(phases(r, "finished")[0]["received_power"])
        self.assertTrue(all(s["radios"] == "unreported" for s in phases(r, "serving")))

    def test_power_and_flow_have_identical_final_file_counts(self):
        flow, power = RECORDS["radio-flow"], RECORDS["radio-power"]
        for key in ("ram_image_sha256", "oem_set_sha256", "pr_set_sha256"):
            self.assertEqual(flow[key], power[key])
        self.assertEqual([key for key, sha in flow["modules_sha256"].items()
                          if sha != power["modules_sha256"][key]], ["alioth_ipcr.ko"])

        def counts(r):
            row, = phases(r, "pr_final")
            return {k: v for k, v in row.items() if k not in ("utc", "ms")}
        self.assertEqual(counts(power), counts(flow))

    def test_dwell_preserves_boot_modules_configuration_and_control_sequence(self):
        old, new = RECORDS["radio-power"], RECORDS["radio-dwell"]
        for key in ("ram_image_sha256", "boot_b_before_and_after_sha256", "modules_sha256",
                    "oem_set_sha256", "pr_set_sha256"):
            self.assertEqual(new[key], old[key])
        self.assertNotEqual(new["trial_library_sha256"], old["trial_library_sha256"])
        self.assertEqual(next(q["ms"] for q in phases(new, "transfer") if q["amss"]), 2487)
        self.assertEqual([m["ms"] for m in phases(new, "mode")],
                         [7055, 9091, 11161, 14266, 76482, 81669])
        self.assertEqual([phases(new, p)[0]["ms"] for p in ("lower", "enable", "scan")],
                         [9110, 14357, 81769])

        def file_counts(r):
            row, = phases(r, "pr_final")
            return {k: v for k, v in row.items() if k not in ("utc", "ms")}

        self.assertEqual(file_counts(new), file_counts(old))
        before, after = ([q for q in r["reports"] if "txn" in q] for r in (old, new))
        self.assertEqual([q["phase"] for q in after], [q["phase"] for q in before])
        # Compare response timestamps. The records do not contain transmit times.
        self.assertEqual(after[16]["ms"] - after[15]["ms"], 62024)
        self.assertEqual(after[23]["ms"] - after[15]["ms"], 67412)
        self.assertEqual(before[23]["ms"] - before[15]["ms"], 7441)

    def test_dwell_lte_power_is_valid_without_registration_or_a_scan_list(self):
        r = RECORDS["radio-dwell"]
        self.assertEqual([(s["registration"], s["radios"]) for s in phases(r, "serving")],
                         [("searching", "unreported"), ("not_registered", "unreported"),
                          ("searching", "lte"), ("searching", "lte")])
        scan, = phases(r, "scan")
        self.assertEqual((scan["txn"], scan["result"], scan["error"]), (24, "qmi_error", 70))
        self.assertFalse({"count", "scan_status", "radios"} & scan.keys())
        signal, = phases(r, "signal")
        strength, = phases(r, "strength")
        self.assertEqual((signal["result"], signal["ms"], signal["readings"]), ("ok", 82948, 2))
        self.assertEqual((strength["result"], strength["ms"], strength["readings"]), ("ok", 83018, 1))
        self.assertEqual((signal["lte_rssi"], signal["lte_rsrp"]), (-52, -78))
        self.assertEqual(strength["lte_rssi"], signal["lte_rssi"])
        self.assertNotIn("lte_rsrp", strength)
        self.assertTrue(phases(r, "finished")[0]["received_power"])
        self.assertFalse(any(phases(old, "finished")[0]["received_power"]
                             for name, old in QUERIED.items() if name not in ("radio-dwell", "radio-status")))

    def test_status_two_fresh_measurements_without_scan(self):
        old, new = RECORDS["radio-dwell"], RECORDS["radio-status"]
        for key in ("ram_image_sha256", "boot_b_before_and_after_sha256", "modules_sha256",
                    "oem_set_sha256", "pr_set_sha256"):
            self.assertEqual(new[key], old[key])
        for record in (old, new):
            final, = phases(record, "pr_final")
            self.assertEqual((final["completed"], final["stat_done"], final["resume_control"]), (8, 3, 6))
        self.assertEqual(next(q["ms"] for q in phases(new, "transfer") if q["amss"]), 2484)
        queries = [row for row in new["reports"] if "txn" in row]
        self.assertEqual(Counter(q["result"] for q in queries), {"ok": 27})
        self.assertFalse(phases(new, "scan"))
        self.assertGreaterEqual(queries[16]["ms"] - queries[15]["ms"], 62000)
        self.assertEqual([(q["txn"], q["registration"], q["radios"]) for q in phases(new, "serving")[-2:]],
                         [(23, "searching", "lte"), (25, "searching", "lte")])
        readings = phases(new, "signal")
        self.assertEqual([(q["txn"], q["ms"], q["lte_rsrp"], q["lte_rssi"]) for q in readings],
                         [(24, 81922, -90, -68), (26, 90048, -90, -68)])
        self.assertEqual(readings[1]["ms"] - readings[0]["ms"], 8126)
        strength, = phases(new, "strength")
        self.assertEqual((strength["txn"], strength["lte_rssi"]), (27, -68))

    def test_status_drawn_evidence_is_aggregate_and_channel_is_gone(self):
        new = RECORDS["radio-status"]
        self.assertTrue(new["wake_permitted"])
        for key, file in (("ui_patch_sha256", "0010-x55-status.patch"), ("ui_reader_sha256", "x55_status.dart")):
            data = (ROOT / "desktop-signal-v0712" / file).read_bytes()
            self.assertEqual(hashlib.sha256(data).hexdigest(), new[key])
        self.assertEqual(new["ui_aot_sha256"], "de01c49dc09ff5662528c39756ce2afb74feb949b746fa7cb09f4dd0c6d0cbaa")
        status, = phases(new, "status")
        self.assertEqual(set(status), {"utc", "phase", "published", "drawn", "cleared"})
        self.assertEqual((status["published"], status["drawn"], status["cleared"]), (2, 2, True))
        self.assertEqual([row["phase"] for row in new["reports"][-7:]],
                         ["status", "finished", "pr_final", "ram_clear", "clean", "return", "daily"])
        self.assertTrue(phases(new, "finished")[0]["received_power"])
        self.assertIs(phases(new, "daily")[0]["status_absent"], True)
        limits = (-115, -105, -95, -85)
        self.assertEqual([sum(q["lte_rsrp"] >= lim for lim in limits) for q in phases(new, "signal")], [3, 3])

    def test_verifying_files_does_not_mean_delivering_them(self):
        record = RECORDS["radio-pr"]
        self.assertTrue(record["reports"][0]["pr_verified"])
        self.assertEqual(len(phases(record, "pr_verified")), 1)
        final, = phases(record, "pr_final")
        for field in ("active", "rrq", "pr_opened", "data_packets", "data_bytes", "completed",
                      "expired", "invalid", "denied", "replayed", "missing", "cancelled", "stat_done"):
            self.assertEqual(final[field], 0)

    def test_wire_instance_is_the_only_change_to_the_experiment(self):
        old, new = RECORDS["radio-pr"], RECORDS["radio-iid3"]
        for key in old.keys() - {"ram_boot_utc", "modules_sha256", "trial_library_sha256", "reports"}:
            self.assertEqual(old[key], new[key])
        a, b = old["modules_sha256"], new["modules_sha256"]
        self.assertEqual([key for key in a if a[key] != b[key]], ["alioth_ipcr.ko"])
        builder = runpy.run_path(str(RADIO / "bundle_iid3.py"))
        self.assertEqual(builder["iid3_library"]().replace(b["alioth_ipcr.ko"], a["alioth_ipcr.ko"]),
                         builder["PR"]["pr_library"]())

    def test_raw_instance_refused_writes_with_no_reads(self):
        record = RECORDS["radio-iid3"]
        counts = phases(record, "pr")
        self.assertEqual([r["denied"] for r in counts], [0, 1, 14, 15])
        final, = phases(record, "pr_final")
        self.assertEqual(final["denied"], 15)
        for field in ("rrq", "pr_opened", "data_packets", "data_bytes", "completed", "active",
                      "expired", "invalid", "replayed", "missing", "cancelled", "stat_done"):
            self.assertEqual(final[field], 0)
        # Denials can include disallowed RRQ paths, but those also increment
        # rrq. Replay WRQ only, without any filenames or data from the phone.
        api = runpy.run_path(str(RADIO / "pr_service.py"))
        service = api["PrService"](None, {})
        for i in range(15):
            error, release = service.handle(1, b"\0\2example\0octet\0", i)
            self.assertEqual((error[:4], release), (b"\0\5\0\2", b""))
        self.assertEqual(service.summary(), {k: v for k, v in final.items()
                                             if k not in {"utc", "phase", "ms"}})
        service.close()


if __name__ == "__main__":
    unittest.main()
