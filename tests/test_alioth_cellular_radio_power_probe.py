"""Replay the K40 power sequence with synthetic replies, file traffic and time."""
import json
from pathlib import Path
import runpy
import struct
import unittest
from unittest.mock import patch


RADIO = Path(__file__).resolve().parents[1] / "cellular/radio"
BUNDLE = runpy.run_path(str(RADIO / "bundle_power.py"))
LIB, DWELL = BUNDLE["power_library"](), BUNDLE["dwell_library"]()
RAM = runpy.run_path(str(Path(__file__).with_name("test_alioth_cellular_radio_ram_probe.py")))
TRAY = RAM["OLD"]
MemoryReplay = RAM["MemoryReplay"]
field, card, physical, mode = (TRAY[k] for k in ("field", "card", "physical", "mode"))
UNKNOWN, NO_SERVICE = TRAY["UNKNOWN"], TRAY["NO_SERVICE"]
SHUTDOWN, LOW, OFFLINE, ONLINE = (field(1, bytes([n])) for n in (5, 1, 3, 0))
SEARCHING = field(1, b"\2" + bytes(4))
REGISTERED = field(1, b"\1" + bytes(4))
MODES = [SHUTDOWN] * 2 + [LOW] * 2 + [ONLINE] * 2
PAIR = ["card", "physical", "mode"] * 2
ACTIONS = ("lower", "enable", "scan")
IDLE = " ".join(["0"] * 13) + "\n"


class PowerReplay(MemoryReplay):
    def __init__(self, *, library=LIB, **options):
        with patch.dict(MemoryReplay.__init__.__globals__, {"LIB": library}):
            super().__init__(**{"mode": MODES, **options})
        self.lib["status"] = lambda path: self.counters(path) + IDLE
        self.trial = self.lib["PowerTrial"]([], 0, self.service)
        self.sent_at = []

    def write(self, body):
        if body == b"drop\n":
            return super().write(body)
        if self.closes != self.txn or self.txn >= 27:
            raise AssertionError("overlapping or excess transaction")
        self.sent_at.append(self.sec)
        packet = bytes.fromhex(body.decode("ascii"))
        if len(packet) == 8:
            return super().write(body)

        # Independently validate service, transaction, DMS message and single mode TLV.
        expected = struct.pack("<BBHHH", 2, 0, self.txn + 1, 0x2E, 4) + b"\1\1\0"
        if packet not in (expected + b"\1", expected + b"\0"):
            raise AssertionError("unexpected mode request")
        kind = "lower" if packet[-1] == 1 else "enable"
        self.queries.append(kind)
        self.txn += 1
        value = self.options.get(kind, b"")
        if value is None:
            return
        result = (field(2, struct.pack("<HH", 1, value)) if isinstance(value, int)
                  else field(2, bytes(4)) + value)
        self.response = struct.pack("<BHHH", 2, self.txn, 0x2E, len(result)) + result

    def run(self):
        try:
            self.trial.run()
        finally:
            self.service.close()
            if self.closes != self.txn or any(self.queries.count(k) > 1 for k in ACTIONS):
                raise AssertionError("unclosed transaction or repeated action")
        end, = self.rows("finished")
        return end


class PowerProbe(unittest.TestCase):
    def verify(self, replay, *actions):
        end = replay.run()
        self.assertEqual([q for q in replay.queries if q in ACTIONS], list(actions))
        self.assertEqual((end["sent"], end["answers"]), (replay.txn, replay.answers))
        for kind in ACTIONS:
            self.assertIs(end[kind + "_sent"], kind in actions)
            self.assertEqual(len(replay.rows(kind)), int(kind in actions))
        self.assertGreaterEqual(replay.sent_at[0], 7)
        self.assertLess(replay.sec, 405)
        self.assertTrue(replay.service.closed)
        self.assertEqual(replay.rows("pr_final")[0]["tx_blocked"], "none")
        log = json.dumps(replay.log).lower()
        for marker in ("secret", b"SECRET".hex(), "/readwrite/"):
            self.assertNotIn(marker, log)
        private = {"raw", "payload", "iccid", "eid", "imsi", "aid", "mcc", "mnc", "cell_id",
                   "network_name", "operator"}
        self.assertFalse(any(private.intersection(row) for row in replay.log))
        return end

    def test_bundle_entry_point_status_limit_and_lower_transaction_ids(self):
        self.assertEqual(LIB.count("PowerTrial(handles, started, service).run()"), 1)
        env = {}
        exec(LIB, env)
        for sent, answers in ((27, 27), (28, 27), (27, 28)):
            line = ("hello=1 announcements=23 services=7 target=1 "
                    f"sent={sent} answers={answers} ignored=0\n")
            env["status"] = lambda _, text=line: text
            if sent == answers:
                self.assertEqual(env["radio_status"]()["sent"], 27)
            else:
                with self.assertRaisesRegex(env["TrialStop"], "ipcr_counters"):
                    env["radio_status"]()
        for bad in (True, 1.0, 0, -1, 65536):
            with self.assertRaises(ValueError):
                env["pr_request"]("lower", bad)

    def test_shutdown_requires_fresh_pairs_and_registration_before_each_action(self):
        r = PowerReplay(serving=SEARCHING)
        r.requests.extend([b"\1\0\2" + RAM["CHECK"], b"\1\0\3\0\1SECRET"])
        end = self.verify(r, *ACTIONS)
        expected = []
        for kind in ACTIONS:
            expected += PAIR + ["serving", kind]
        self.assertEqual(r.queries, expected + ["serving", "signal", "strength"])
        self.assertEqual((end["sent"], end["answers"]), (27, 27))
        self.assertLess(r.sent_at[0], 8)  # healthy early link, no old 45 s delay
        self.assertEqual([row["mode"] for row in r.rows("mode")],
                         ["shutting_down"] * 2 + ["low_power"] * 2 + ["online"] * 2)
        self.assertEqual(r.rows("pr_final")[0]["ram_check_written"], 1)
        self.assertTrue(end["received_power"])
        scan, = r.rows("scan")
        self.assertEqual((scan["count"], scan["radios"]), (1, "lte"))
        self.assertEqual(r.rows("signal")[0]["lte_rsrp"], -104)
        for kind in ACTIONS:
            with self.assertRaises(r.lib["TrialStop"]):
                r.trial.query(kind)

    def test_initial_mode_skips_unnecessary_changes_but_still_rechecks_online(self):
        for start in (LOW, OFFLINE, ONLINE):
            with self.subTest(start=start):
                r = PowerReplay(mode=[start] * 2 + [ONLINE] * 2)
                actions = ("scan",) if start == ONLINE else ("enable", "scan")
                self.verify(r, *actions)
                self.assertEqual(r.queries[:7], PAIR + ["serving"])
                scan = r.queries.index("scan")
                self.assertEqual(r.queries[scan - 7:scan], PAIR + ["serving"])
                self.assertEqual(r.queries[:scan].count("mode"), 4)
                if start != ONLINE:
                    self.assertEqual(r.queries[7], "enable")
                # This shorter path still has spare transactions. A second
                # action must be refused even before hitting the global limit.
                for kind in ACTIONS:
                    with self.assertRaises(r.lib["TrialStop"]):
                        r.trial.query(kind)

    def test_each_failed_set_is_spent_even_when_later_modes_would_look_good(self):
        for kind in ("lower", "enable"):
            for error in (None, 3, 52, 69, 79, 82, 83, 98, 115):
                with self.subTest(kind=kind, error=error):
                    r = PowerReplay(**{kind: error})
                    self.verify(r, *ACTIONS[:ACTIONS.index(kind) + 1])
                    reply, = r.rows(kind)
                    self.assertEqual(reply["result"], "timeout" if error is None else "qmi_error")
                    self.assertEqual(reply.get("error"), error)
                    if error is None:
                        start = r.sent_at[r.queries.index(kind)]
                        self.assertAlmostEqual(reply["ms"] / 1000 - start, 8, delta=0.05)

    def test_intervening_read_consumes_the_decision_for_each_action(self):
        for stage, target in enumerate(ACTIONS):
            with self.subTest(target=target):
                r = PowerReplay()
                query = r.trial.query

                def interrupted(kind):
                    if kind == target:
                        query("signal")
                    return query(kind)

                r.trial.query = interrupted
                with self.assertRaisesRegex(r.lib["TrialStop"], "power_gate"):
                    r.run()
                self.assertEqual(r.queries[-2:], ["serving", "signal"])
                self.assertEqual([q for q in r.queries if q in ACTIONS], list(ACTIONS[:stage]))
                self.assertIsNone(r.trial.authorized)

    def test_acknowledgement_alone_and_changed_or_unknown_modes_never_advance(self):
        for stage, bad_modes in enumerate((
                ([SHUTDOWN, LOW], [LOW, OFFLINE], [ONLINE, SHUTDOWN], [mode(6)] * 2),
                ([LOW, ONLINE], [OFFLINE] * 2, [SHUTDOWN] * 2, [ONLINE] * 2),
                ([LOW, ONLINE], [ONLINE, OFFLINE], [SHUTDOWN] * 2, [LOW] * 2))):
            for pair in bad_modes:
                with self.subTest(stage=stage, pair=pair):
                    modes = MODES.copy()
                    modes[stage * 2:stage * 2 + 2] = pair
                    self.verify(PowerReplay(mode=modes), *ACTIONS[:stage])
        self.verify(PowerReplay(mode=[ONLINE] * 3 + [LOW]))
        self.verify(PowerReplay(mode=[ONLINE] * 2 + [LOW] * 2))

    def test_every_stage_fails_closed_on_unknown_slots_restrictions_and_service_loss(self):
        for stage in range(3):
            for key, good, bad in (
                    ("card", TRAY["logical"](), UNKNOWN),
                    ("physical", physical(1, 1), physical(1, 0)),
                    ("physical", physical(1, 1), None),
                    ("card", TRAY["logical"](), 82),
                    ("mode", None, mode((5, 1, 0)[stage], locked=1)),
                    ("mode", None, mode((5, 1, 0)[stage], mask=128)),
                    ("mode", None, 83), ("mode", None, None),
                    ("serving", NO_SERVICE, None), ("serving", NO_SERVICE, 74),
                    ("serving", NO_SERVICE, field(1, b"\3" + bytes(4))),
                    ("serving", NO_SERVICE, field(1, b"\4" + bytes(4)))):
                with self.subTest(stage=stage, field=key, bad=bad):
                    seq = MODES.copy() if key == "mode" else [good] * 6
                    seq[stage if key == "serving" else 2 * stage + 1] = bad
                    self.verify(PowerReplay(**{key: seq}), *ACTIONS[:stage])

    def test_first_of_two_samples_is_also_required(self):
        for stage in range(3):
            with self.subTest(stage=stage):
                slots = [physical(1, 1)] * 6
                slots[2 * stage] = physical(0, 1)
                self.verify(PowerReplay(physical=slots), *ACTIONS[:stage])
        self.verify(PowerReplay(mode=[mode(x) for x in (5, 5, 1, 1, 0, 0)]), *ACTIONS)

    def test_card_or_registration_at_any_stage_aborts_and_closes_the_service(self):
        for stage in range(3):
            for key, good, bad, reason in (
                    ("card", TRAY["logical"](), card(1, 0), "unexpected_sim"),
                    ("physical", physical(1, 1), physical(1, 2), "unexpected_sim"),
                    ("serving", NO_SERVICE, REGISTERED, "unexpected_registration")):
                with self.subTest(stage=stage, field=key):
                    prior = stage if key == "serving" else 2 * stage + 1
                    r = PowerReplay(**{key: [good] * prior + [bad]})
                    with self.assertRaisesRegex(r.lib["TrialStop"], reason):
                        r.run()
                    self.assertTrue(r.service.closed)
                    self.assertEqual([q for q in r.queries if q in ACTIONS], list(ACTIONS[:stage]))

    def test_private_tlvs_and_malformed_replies(self):
        opaque = field(16, b"\2" + struct.pack("<IIBB", 1, 1, 0, 6) + b"SECRET" +
                       struct.pack("<IIBB", 1, 0, 1, 0))
        self.verify(PowerReplay(physical=opaque))
        extra = field(0x90, b"SECRET")
        r = PowerReplay(physical=physical(1, 1) + extra, card=TRAY["logical"]() + extra,
                        mode=[m + extra for m in MODES], lower=extra, enable=extra,
                        serving=NO_SERVICE + extra, signal=extra, strength=extra)
        self.verify(r, *ACTIONS)
        for kind in ("lower", "enable"):
            r = PowerReplay(**{kind: b"\x10\x06\x00X"})
            with self.assertRaisesRegex(r.lib["TrialStop"], "qmi_format"):
                r.run()
            self.assertEqual(r.queries[-1], kind)

    def test_observed_online_and_rejected_scan_with_synthetic_responses(self):
        replay = PowerReplay(mode=[field(1, bytes([v])) for v in (5, 5, 1, 1, 0, 0)],
                             serving=[SEARCHING, NO_SERVICE, SEARCHING],
                             scan=70, signal=74, strength=b"")
        self.verify_observations("power", replay)

    def test_observed_lte_after_dwell_despite_rejected_scan(self):
        # Recreate only the reported measurements. No wire frames were saved.
        lte = field(1, bytes([2, 0, 0, 0, 1, 8]))
        replay = PowerReplay(library=DWELL, serving=[SEARCHING, NO_SERVICE, lte, lte],
                             scan=70, signal=field(0x14, struct.pack("<bbhh", -52, 0, -78, 0)),
                             strength=field(1, struct.pack("<bB", -52, 8)))
        self.verify_observations("dwell", replay)

    def verify_observations(self, name, replay):
        reports = json.loads((Path(__file__).with_name("fixtures") /
                              f"k40-x55-radio-{name}.json").read_text())["reports"]
        self.verify(replay, *ACTIONS)

        def decisions(rows):
            return [{k: v for k, v in row.items() if k not in ("ms", "temp_decic", "charge", "usb", "utc")}
                    for row in rows if "txn" in row or row["phase"] == "finished"]
        self.assertEqual(decisions(replay.log), decisions(reports))

    def test_scan_results_and_actual_power_are_independent(self):
        r = PowerReplay(signal=74, strength=b"")
        self.assertFalse(self.verify(r, *ACTIONS)["received_power"])
        self.assertEqual(r.rows("scan")[0]["count"], 1)
        for strength, received in ((b"", False), (field(1, struct.pack("<bB", -79, 8)), True)):
            r = PowerReplay(scan=52, signal=field(21, b"\x80"), strength=strength)
            self.assertIs(self.verify(r, *ACTIONS)["received_power"], received)
            self.assertNotIn("count", r.rows("scan")[0])

    def test_search_timeout_and_supervision(self):
        for delay in (299.9, 301):
            r = PowerReplay(scan_delay=delay)
            self.verify(r, *ACTIONS)
            row, = r.rows("scan")
            self.assertEqual(row["result"], "ok" if delay < 300 else "timeout")
            self.assertAlmostEqual(row["ms"] / 1000 - r.scan_start, min(delay, 300), delta=0.05)
        for key, reason in (("unplug", "supply"), ("lost", "mission_lost")):
            r = PowerReplay(scan=None, **{key: 108})
            with self.assertRaisesRegex(r.lib["TrialStop"], reason):
                r.run()
            self.assertEqual(r.queries[-1], "scan")
            self.assertTrue(r.service.closed)

    def test_late_start_reserves_time_for_final_measurements(self):
        r = PowerReplay(mode=ONLINE)
        wait = r.trial.wait_for_link

        def delayed_start():
            wait()
            r.trial.pause(86)

        r.trial.wait_for_link = delayed_start
        end = self.verify(r)
        self.assertEqual(r.rows("skipped")[0]["reason"], "time_budget")
        self.assertTrue(end["received_power"])
        self.assertEqual(r.queries[-3:], ["serving", "signal", "strength"])

    def test_total_deadline_prevents_any_further_query(self):
        r = PowerReplay()
        self.addCleanup(r.service.close)
        self.assertEqual(r.lib["PR_LIMIT"], 405)
        r.trial.wait_for_link()
        r.sec = 405
        with self.assertRaisesRegex(r.lib["TrialStop"], "trial_timeout"):
            r.trial.query("card")
        self.assertFalse(r.queries)

    def test_minute_dwell_only_moves_the_two_online_samples_and_subsequent_requests(self):
        self.assertEqual(DWELL.replace('((62, 5), ("online",))', '((2, 5), ("online",))'), LIB)
        options = dict(serving=[SEARCHING, NO_SERVICE, SEARCHING], scan=70, signal=74, strength=b"")
        old, new = PowerReplay(**options), PowerReplay(library=DWELL, **options)
        for r in (old, new):
            end = self.verify(r, *ACTIONS)
            self.assertFalse(end["received_power"])
            self.assertEqual((end["sent"], end["answers"]), (27, 27))
            self.assertEqual(r.rows("scan")[0]["error"], 70)
        self.assertEqual(old.queries, new.queries)
        split = new.queries.index("enable") + 1
        self.assertEqual(old.sent_at[:split], new.sent_at[:split])
        self.assertEqual(new.queries[split:], PAIR + ["serving", "scan", "serving", "signal", "strength"])
        for before, after in zip(old.sent_at[split:], new.sent_at[split:]):
            self.assertAlmostEqual(after - before, 60, delta=0.05)
        self.assertGreaterEqual(new.sent_at[split] - new.sent_at[split - 1], 62)
        self.assertGreaterEqual(new.scan_start - new.sent_at[split - 1], 67)

    def test_minute_dwell_services_files_and_invalidates_old_empty_slot_decisions(self):
        r = PowerReplay(library=DWELL)
        seen = []

        def receive():
            if not seen and r.sec >= 45:
                seen.append((r.txn, r.trial.empty_samples, r.trial.unregistered, r.trial.authorized))
                r.requests.extend([b"\1\0\2" + RAM["CHECK"], b"\1\0\3\0\1SECRET"])
            return r.receive()

        r.lib["pr_receive"] = receive
        self.verify(r, *ACTIONS)
        self.assertEqual(seen, [(16, 0, False, None)])
        self.assertEqual(r.rows("pr_final")[0]["ram_check_written"], 1)
        self.assertTrue(any(row["ms"] < 50000 and row["ram_check_written"] == 1
                            for row in r.rows("pr")))

    def test_minute_dwell_aborts_on_unplug_thermal_or_link_loss_before_resampling(self):
        for key, reason in (("unplug", "supply"), ("hot", "supply"),
                            ("lost", "mission_lost"), ("drop", "control_lost")):
            with self.subTest(failure=key):
                r = PowerReplay(library=DWELL, **{key: 49})
                if key == "drop":
                    r.lib["radio_status"] = lambda: r.link() if r.sec < 49 else {}
                if key == "hot":
                    env = {}
                    exec(DWELL, env)
                    env["TrialStop"] = r.lib["TrialStop"]
                    r.lib["supply"] = env["supply"]

                def read_sensor(path):
                    return {"present": "1", "online": "1", "power_role": "sink", "health": "Good",
                            "capacity": "88", "temp": "399" if r.sec < 49 else "400"}[path.name]

                with patch.object(Path, "read_text", read_sensor), self.assertRaisesRegex(r.lib["TrialStop"], reason):
                    r.run()
                self.assertTrue(49 <= r.sec < 49.13)
                self.assertEqual(r.queries[-1], "enable")
                self.assertTrue(r.service.closed)

    def test_minute_dwell_requires_fresh_empty_unrestricted_unregistered_online_pair(self):
        for i in (4, 5):
            for key, good, bad, stop in (
                    ("physical", physical(1, 1), physical(2, 1), "unexpected_sim"),
                    ("card", TRAY["logical"](), UNKNOWN, None),
                    ("mode", None, mode(0, locked=1), None),
                    ("mode", None, LOW, None),
                    ("serving", SEARCHING, REGISTERED, "unexpected_registration")):
                with self.subTest(field=key, sample=i):
                    values = MODES.copy() if key == "mode" else [good] * 6
                    values[2 if key == "serving" else i] = bad
                    r = PowerReplay(library=DWELL, **{key: values})
                    if stop:
                        with self.assertRaisesRegex(r.lib["TrialStop"], stop):
                            r.run()
                    else:
                        self.verify(r, "lower", "enable")
                    self.assertGreaterEqual(r.sec, 76)
                    self.assertNotIn("scan", r.queries)
                    self.assertTrue(r.service.closed)

    def test_minute_dwell_keeps_original_search_and_total_deadlines(self):
        for delay in (299.9, 301):
            r = PowerReplay(library=DWELL, scan_delay=delay)
            self.verify(r, *ACTIONS)
            row, = r.rows("scan")
            self.assertEqual(row["result"], "ok" if delay < 300 else "timeout")
            self.assertAlmostEqual(row["ms"] / 1000 - r.scan_start, min(delay, 300), delta=0.05)
            self.assertLess(r.sec, 405)
        r = PowerReplay(library=DWELL)
        wait = r.trial.wait_for_link

        def delayed_start():
            wait()
            r.trial.pause(15)

        r.trial.wait_for_link = delayed_start
        self.verify(r, "lower", "enable")
        self.assertEqual(r.rows("skipped")[0]["reason"], "time_budget")


if __name__ == "__main__":
    unittest.main()
