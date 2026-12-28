"""Offline replay of the supervised two-physical-slot K40 trial."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import runpy
import struct
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
RADIO = ROOT / "cellular/radio"
BUNDLE = runpy.run_path(str(RADIO / "bundle_tray.py"))
LIB = BUNDLE["tray_library"]()
PR = runpy.run_path(str(Path(__file__).with_name("test_alioth_cellular_radio_pr_probe.py")))
ConfigTrial, field, card, physical, mode = (PR[k] for k in ("ConfigTrial", "field", "card", "physical", "mode"))
UNKNOWN = card(0, 0, valid=[0, 0])
ABSENT = bytes(6)
NO_ATR = b"\2\0\0\0\3\0"
ONLINE = field(1, b"\0")
OFFLINE = field(1, b"\3")
NO_SERVICE = field(1, bytes(5))


def logical(a=NO_ATR, b=NO_ATR, flags=None):
    states = field(16, bytes(8) + b"\x02" + a + b)
    return states if flags is None else states + field(18, flags)


class TrayReplay(ConfigTrial):
    def __init__(self, *, library=LIB, **options):
        with patch.dict(ConfigTrial.__init__.__globals__, {"LIB": library}):
            super().__init__(**{"mode": [OFFLINE, OFFLINE, ONLINE], "card": logical(),
                                "serving": NO_SERVICE, **options})
        self.trial = self.lib["TrayTrial"]([], 0, self.service)
        self.scan_start = None

    def write(self, body):
        super().write(body)
        if body != b"drop\n" and self.queries[-1] == "scan":
            self.scan_start = self.sec

    def read(self):
        if (self.queries[-1] == "scan" and
                self.sec - self.scan_start < self.options.get("scan_delay", 0)):
            return None
        return super().read()

    def rows(self, phase):
        return [row for row in self.log if row["phase"] == phase]


class TrayProbe(unittest.TestCase):
    def test_previous_unknown_then_physical_absent_and_logical_no_atr(self):
        r = TrayReplay(card=[UNKNOWN, logical()], physical=[physical(0, 0), physical(1, 1)],
                       mode=[OFFLINE] * 3 + [ONLINE], signal=[74, PR["OLD"]["DEFAULT"]["signal"]],
                       strength=b"")
        r.requests += [b"\1\0\2example\0octet\0"] * 15
        end = r.run()
        self.assertEqual((end["sent"], end["answers"]), (24, 24))
        self.assertTrue(all(end[k] for k in ("enable_sent", "scan_sent", "received_power", "empty_confirmed")))
        group = ["card", "physical", "mode"]
        self.assertEqual(r.queries, group * 3 + ["serving", "enable"] + group * 2 +
                         ["signal", "strength", "serving", "scan", "serving", "signal", "strength"])
        self.assertFalse(r.rows("card")[0]["compatible"])
        for row in r.rows("card")[1:]:
            self.assertTrue(row["compatible"])
            for slot in ("card0", "card1"):
                self.assertEqual((row[slot], row[slot + "_reason"]), ("error", "no_atr"))
        self.assertEqual(r.rows("signal")[1]["lte_rsrp"], -104)
        self.assertEqual((r.rows("scan")[0]["count"], r.rows("scan")[0]["radios"]), (1, "lte"))
        self.assertNotIn("SECRET", json.dumps(r.log))
        self.assertFalse(r.reads)
        self.assertTrue(r.service.closed)
        self.assertEqual(r.queries.count("scan"), 1)
        for kind in ("enable", "scan"):
            with self.assertRaises(r.lib["TrialStop"]):
                r.trial.query(kind)

    def test_all_absent_no_atr_combinations_and_explicit_validity(self):
        for first in (ABSENT, NO_ATR):
            for second in (ABSENT, NO_ATR):
                for flags in (None, b"\2\1\1"):
                    r = TrayReplay(card=logical(first, second, flags), mode=ONLINE)
                    end = r.run()
                    self.assertTrue(end["scan_sent"])
                    self.assertFalse(end["enable_sent"])

    def test_no_atr_or_logical_absence_alone_never_grants_permission(self):
        for bad in (None, 74, b"", physical(1), physical(0, 1), physical(1, 0),
                    field(16, b"\2" + struct.pack("<IIBB", 1, 1, 0, 6) + b"SECRET" +
                          struct.pack("<IIBB", 1, 0, 0, 0))):
            with self.subTest(bad=bad):
                r = TrayReplay(physical=bad)
                end = r.run()
                self.assertFalse(end["enable_sent"] or end["scan_sent"] or end["empty_confirmed"])
                self.assertNotIn("SECRET", json.dumps(r.log))

    def test_wrong_reason_invalid_slot_or_nonzero_application_count(self):
        application = bytes(6) + b"\x06SECRET" + bytes(7)
        app_error = NO_ATR[:-1] + b"\1" + application
        for bad in (None, 74, b"", card(0), UNKNOWN, logical(flags=b"\2\1\0"),
                    logical(flags=b"\2\0\1"), logical(app_error), logical(NO_ATR, app_error),
                    logical(b"\2\0\0\0\2\0"), logical(ABSENT, b"\2\0\0\0\4\0")):
            with self.subTest(bad=bad):
                r = TrayReplay(card=bad)
                end = r.run()
                self.assertFalse(end["enable_sent"] or end["scan_sent"])
                self.assertNotIn("SECRET", json.dumps(r.log))

    def test_either_present_slot_or_malformed_reply_aborts(self):
        for args, reason in ((dict(card=card(1, 0)), "unexpected_sim"),
                             (dict(physical=physical(1, 2)), "unexpected_sim"),
                             (dict(card=logical(flags=b"\2\1")), "qmi_format"),
                             (dict(serving=field(1, b"\1" + bytes(4))), "unexpected_registration")):
            r = TrayReplay(**args)
            with self.assertRaisesRegex(r.lib["TrialStop"], reason):
                r.run()
            self.assertFalse({"enable", "scan"}.intersection(r.queries))
            self.assertTrue(r.service.closed)

    def test_early_or_late_restriction_and_unknown_registration(self):
        for args in (dict(mode=[mode(3, 128), ONLINE]), dict(mode=mode(3, locked=1)),
                     dict(mode=[83, ONLINE]), dict(mode=mode(6)), dict(physical=[82, physical(1, 1)]),
                     dict(serving=field(1, b"\4" + bytes(4))), dict(serving=74), dict(serving=None)):
            r = TrayReplay(**args)
            end = r.run()
            self.assertFalse(end["enable_sent"] or end["scan_sent"])
        for args in (dict(serving=[NO_SERVICE, None]), dict(serving=[NO_SERVICE, 82]),
                     dict(signal=83), dict(strength=115), dict(mode=[OFFLINE] * 2 + [mode(0, 4), ONLINE])):
            r = TrayReplay(**args)
            end = r.run()
            self.assertTrue(end["enable_sent"])
            self.assertFalse(end["scan_sent"])

    def test_interruption_requires_two_consecutive_pairs(self):
        r = TrayReplay(physical=[physical(1, 1), physical(0, 1), physical(1, 1)], mode=OFFLINE)
        self.assertFalse(r.run()["enable_sent"])
        for key, bad, good in (("physical", physical(1, 0), physical(1, 1)),
                               ("card", UNKNOWN, logical())):
            r = TrayReplay(**{key: [good, good, bad, good]})
            end = r.run()
            self.assertTrue(end["enable_sent"])
            self.assertFalse(end["scan_sent"] or end["empty_confirmed"])

    def test_rejected_or_timed_out_enable_is_spent_even_if_later_online(self):
        for error in (None, 3, 52, 60, 82, 83, 90, 93, 94, 95, 102, 115):
            r = TrayReplay(enable=error)
            end = r.run()
            self.assertTrue(end["enable_sent"])
            self.assertEqual(r.queries.count("enable"), 1)
            self.assertFalse(end["scan_sent"])
            record, = r.rows("enable")
            self.assertEqual(record.get("error"), error)
            self.assertEqual(record["result"], "timeout" if error is None else "qmi_error")
        r = TrayReplay(mode=OFFLINE, signal=74, strength=b"")
        end = r.run()
        self.assertFalse(end["scan_sent"] or end["received_power"])
        self.assertEqual(r.rows("skipped")[0]["reason"], "not_online")

    def test_search_status_and_measurements_are_distinct(self):
        rat = field(17, b"\1\0" + bytes(4) + b"\x08")
        for scan, count, status in ((field(16, b"\0\0") + rat, None, "inconsistent"),
                                    (rat, None, "inconsistent"),
                                    (field(16, b"\0\0"), 0, "unreported"),
                                    (field(16, b"\0\0") + field(19, b"\1\0\0\0"), None, "aborted")):
            r = TrayReplay(scan=scan, signal=74, strength=b"")
            self.assertFalse(r.run()["received_power"])
            answer, = r.rows("scan")
            self.assertEqual((answer["count"], answer["scan_status"], answer["radios"]),
                             (count, status, "unreported"))
        for sample in (-128, -121, -120, -65, -25, -24, 0):
            r = TrayReplay(scan=102, signal=field(21, struct.pack("<b", sample)), strength=b"")
            self.assertEqual(r.run()["received_power"], -120 <= sample <= -25)
            self.assertNotIn("tdscdma_rssi", r.rows("signal")[0])
            self.assertEqual(r.rows("signal")[0].get("tdscdma_rscp"),
                             sample if -120 <= sample <= -25 else None)
            self.assertNotIn("count", r.rows("scan")[0])

    def test_last_tenth_of_a_second_timeout_and_lost_supervision(self):
        for delay in (299.9, 301):
            r = TrayReplay(scan_delay=delay)
            end = r.run()
            self.assertEqual(len(r.rows("scan")), 1)
            self.assertEqual(r.rows("scan")[0]["result"], "ok" if delay < 300 else "timeout")
            self.assertTrue(end["scan_sent"] and end["received_power"])
            self.assertLess(r.sec, 405)
            self.assertGreaterEqual(len(r.rows("waiting")), 29)
            self.assertLess(r.sec - r.scan_start, 302)
        for args, reason in ((dict(unplug=38), "supply"), (dict(lost=108), "mission_lost")):
            r = TrayReplay(scan=None, **args)
            with self.assertRaisesRegex(r.lib["TrialStop"], reason):
                r.run()
            self.assertEqual(r.queries.count("scan"), 1)
            self.assertTrue(r.service.closed)
            self.assertEqual(r.txn, r.closes)

    def test_late_start_preserves_time_for_final_checks(self):
        r = TrayReplay()
        original = r.trial.wait_for_link
        def slow_start():
            original()
            r.trial.pause(78)
        r.trial.wait_for_link = slow_start
        end = r.run()
        self.assertFalse(end["scan_sent"])
        self.assertEqual(r.rows("skipped")[0]["reason"], "time_budget")

    def test_early_device_not_ready_replays_the_physical_record(self):
        r = TrayReplay(mode=OFFLINE, enable=52, signal=74, strength=b"")
        r.requests += [b"\1\0\2example\0octet\0"] * 15
        r.run()
        path = ROOT / "tests/fixtures/k40-x55-radio-tray.json"
        reports = json.loads(path.read_text())["reports"]
        def evidence(rows):
            return [{k: v for k, v in row.items() if k not in {"utc", "ms", "charge", "temp_decic"}}
                    for row in rows if "txn" in row or row["phase"] in ("skipped", "finished", "pr_final")]
        self.assertEqual(evidence(r.log), evidence(reports))

    def test_settling_only_changes_first_sampling_time(self):
        late = BUNDLE["settled_library"]()
        self.assertEqual(late.replace("max(3, 45 - self.elapsed())", "3"), LIB)
        for answer in (52, None, b""):
            opts = {"enable": answer, "mode": OFFLINE if answer == 52 else [OFFLINE, OFFLINE, ONLINE]}
            a = TrayReplay(**opts)
            b = TrayReplay(library=late, **opts)
            self.assertEqual(a.run(), b.run())
            self.assertEqual(a.queries, b.queries)
            self.assertEqual(b.queries.count("enable"), 1)
            self.assertEqual(b.queries.count("scan"), int(answer == b""))
            self.assertGreaterEqual(b.rows("card")[0]["ms"], 45000)
            # The record timestamps the result, including the 8 s wait if lost.
            self.assertTrue(47000 <= b.rows("serving")[0]["ms"] < 47500)
            expected = 55000 if answer is None else 47000
            self.assertTrue(expected <= b.rows("enable")[0]["ms"] < expected + 500)

    def test_settling_keeps_read_only_service_active_before_first_query(self):
        class DelayedRequest(TrayReplay):
            def receive(self):
                if self.sec >= 29:
                    return super().receive()
        r = DelayedRequest(library=BUNDLE["settled_library"](), scan_delay=299.9)
        r.requests.extend([b"\1\0\2example\0octet\0"] * 15)
        end = r.run()
        self.assertTrue(end["scan_sent"])
        self.assertEqual(r.rows("scan")[0]["result"], "ok")
        self.assertLess(r.sec, 405)
        self.assertFalse(r.reads)
        last = r.rows("pr")[-1]
        self.assertEqual(last["denied"], 15)
        self.assertTrue(29000 <= last["ms"] < r.rows("card")[0]["ms"])

    def test_settling_cannot_survive_power_mission_or_control_loss(self):
        for option, reason in (("unplug", "supply"), ("lost", "mission_lost"), ("drop", "control_lost")):
            r = TrayReplay(library=BUNDLE["settled_library"](), **{option: 38})
            if option == "drop":
                r.lib["radio_status"] = lambda: r.link() if r.sec < 38 else {}
            with self.assertRaisesRegex(r.lib["TrialStop"], reason):
                r.run()
            self.assertFalse(r.queries)
            self.assertTrue(r.service.closed)

    def test_settling_never_consumes_an_old_slot_report(self):
        for options in (dict(physical=physical(1, 0)), dict(card=UNKNOWN),
                        dict(mode=mode(3, locked=1)), dict(serving=52)):
            r = TrayReplay(library=BUNDLE["settled_library"](), **options)
            end = r.run()
            self.assertFalse(end["enable_sent"] or end["scan_sent"])
            self.assertGreaterEqual(r.rows("card")[0]["ms"], 45000)

    def test_bundle_uses_pinned_driver_and_one_supervised_entrypoint(self):
        r = TrayReplay()
        expected = {Path(path).name: digest for digest, path in (line.split() for line in
                    (ROOT / "metadata/alioth-candidates.sha256").read_text().splitlines())
                    if path.startswith("out/alioth-x55-radio-tray-v1/") and path.endswith(".ko")}
        self.assertEqual(r.lib["RADIO_MODULES"], expected)
        self.assertNotIn("radio_once", r.lib)
        self.assertNotIn("run_once", r.lib)
        self.assertEqual(LIB.count("def run(self):"), 1)
        self.assertEqual(LIB.count("TrayTrial(handles, started, service).run()"), 1)

    def test_trial_cleanup_on_radio_failure(self):
        cls = runpy.run_path(str(ROOT / "tests/test_alioth_cellular_ram.py"))["Handset"]
        env = cls.setUp.__globals__
        env["LIBRARY"] = LIB
        modules = env["MODULES"] = dict(env["MODULES"], **{"alioth_ipcr.ko": b"radio"})
        phone = cls()
        self.addCleanup(phone.doCleanups)
        phone.setUp()
        phone.trial()
        old = phone.search
        r = TrayReplay()
        @contextmanager
        def prepare():
            yield None, r.dataset
        ctor = Mock(return_value=r.trial)
        r.trial.run = Mock(side_effect=r.lib["TrialStop"]("control_lost"))
        phone.g.update(RADIO_MODULES={k: hashlib.sha256(v).hexdigest() for k, v in modules.items()},
                       status=lambda p: "idle\n" if p.name == "link_status" else phone.initial,
                       pr_protect=Mock(), pr_prepare=prepare, pr_endpoint=Mock(), pr_receive=lambda: None,
                       TrayTrial=ctor, PrService=Mock(return_value=r.service))
        with self.assertRaisesRegex(r.lib["TrialStop"], "control_lost"):
            phone.g["pr_once"](modules)
        ctor.assert_called_once()
        self.assertTrue(r.service.closed)
        self.assertFalse(phone.ram.exists())
        self.assertEqual(old, phone.search)
        self.assertTrue(phone.marker.exists())
        with self.assertRaises(FileExistsError):
            phone.g["pr_once"](modules)

    if os.environ.get("ALIOTH_X55_E2E") == "1":
        def test_independent_rebuilds_and_four_guests(self):
            subprocess.run([sys.executable, "-IB", RADIO / "build_tray.py", "--check"],
                           cwd=ROOT, check=True, timeout=420)


if __name__ == "__main__":
    unittest.main()
