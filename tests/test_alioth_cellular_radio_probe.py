"""No USB, no hardware and no modem files. Exercise the bounded phone library."""
import errno
import hashlib
import json
import os
from pathlib import Path
import runpy
import stat
import struct
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
RADIO = ROOT / "cellular/radio"
LIB = runpy.run_path(str(RADIO / "bundle.py"))["radio_library"]()


def load():
    module = {}
    exec(compile(LIB, "k40-radio", "exec"), module)
    return module


def field(tag, data):
    return struct.pack("<BH", tag, len(data)) + data


def card(*slots, valid=None):
    tlv = field(16, bytes(8) + bytes([len(slots)]) + b"".join(bytes([i]) + bytes(5) for i in slots))
    return tlv if valid is None else tlv + field(18, bytes([len(valid), *valid]))


OK = field(2, bytes(4))
DEFAULT = {
    "card": card(0, 0),
    "mode": field(1, b"\x00"),
    "serving": field(1, bytes([2, 0, 0, 0, 1, 8])),
    "signal": field(20, struct.pack("<bbhh", -80, -10, -104, 53)),
    "strength": field(1, struct.pack("<bB", -79, 8)),
    "scan": field(16, struct.pack("<H", 1) + bytes(5) + b"\x06SECRET") +
            field(17, struct.pack("<H", 1) + bytes(4) + b"\x08") + field(19, bytes(4)),
}


class Replay:
    def __init__(self, **options):
        self.lib = load()
        self.sec = 0
        self.log = []
        self.queries = []
        self.closes = 0
        self.txn = self.answers = 0
        self.response = None
        self.options = options
        self.lib.update(controller=lambda: "mhi3", radio_sample=self.state, radio_status=self.link,
                        drain=self.drain, supply=self.power, radio_write=self.write,
                        radio_read=self.read, emit=lambda **row: self.log.append(row),
                        time=SimpleNamespace(monotonic=lambda: self.sec, sleep=self.advance))
        self.trial = self.lib["RadioTrial"]([], 0)

    def advance(self, delay):
        assert 0 < delay <= 0.25
        self.sec += delay

    def state(self, ctrl):
        assert ctrl == "mhi3"
        mission = self.sec >= 2.5 and self.sec < self.options.get("lost", 500)
        return dict(driver="amss" if mission else "bhi", cached="amss" if mission else "sbl",
                    sbl=1, amss=int(mission), ipcr_bound=mission, runtime_bound=mission,
                    error="none", unknown=0, requested=[6, 8], ended=[6, 8])

    def link(self):
        if self.sec < 2.5:
            return {}
        return dict(hello=1, announcements=23, services=self.options.get("services", 7),
                    target=self.options.get("target", 1), sent=self.txn, answers=self.answers,
                    ignored=0)

    def power(self):
        if self.sec >= self.options.get("unplug", 500):
            raise self.lib["TrialStop"]("supply")
        return dict(charge=82, usb=True, temp_decic=302)

    def drain(self, ctrl, phases, opened):
        if self.sec >= 2.5 and not self.options.get("missing_event"):
            phases[:] = ["sbl", "amss"]
        opened.update([6, 8, 21])

    def write(self, command):
        if command == b"drop\n":
            self.closes += 1
            self.response = None
            return
        assert self.closes == self.txn
        assert len(command) == 17 and command.endswith(b"\n")
        service, request, txn, msg, length = struct.unpack("<BBHHH", bytes.fromhex(command.decode()))
        self.txn += 1
        assert txn == self.txn and request == length == 0
        kind, = [k for k, pair in self.lib["QMI_QUERIES"].items() if (service, msg) == pair]
        self.queries.append(kind)
        value = self.options.get(kind, DEFAULT[kind])
        if isinstance(value, list):
            value = value[min(len(value), self.queries.count(kind)) - 1]
        if value is None:
            return
        if isinstance(value, int):
            body = field(2, struct.pack("<HH", 1, value))
        else:
            body = OK + value
        self.response = struct.pack("<BHHH", 2, txn, msg, len(body)) + body

    def read(self):
        if self.response is not None:
            self.answers += 1
        return self.response

    def run(self):
        self.trial.run()
        assert self.closes == self.txn
        assert self.txn <= 24
        return self.log[-1]


class Trial(unittest.TestCase):
    def test_healthy_empty_tray_stable_amss_one_scan_no_network_identity(self):
        r = Replay()
        end = r.run()
        self.assertEqual(r.queries, ["card", "mode"] * 2 + ["serving", "signal", "strength",
                          "card", "mode", "scan", "serving", "signal", "strength"])
        self.assertEqual(end["answers"], end["sent"])
        self.assertTrue(end["scan_sent"] and end["empty_confirmed"] and end["received_power"])
        self.assertNotIn("SECRET", json.dumps(r.log))
        scan, = [i for i in r.log if i["phase"] == "scan"]
        self.assertEqual((scan["radios"], scan["count"]), ("lte", 1))
        self.assertTrue(all(i["lte_rsrp"] == -104 for i in r.log if i["phase"] == "signal"))
        self.assertGreaterEqual(next(i["ms"] for i in r.log if i["phase"] == "card"), 4500)
        with self.assertRaisesRegex(r.lib["TrialStop"], "scan_gate"):
            r.trial.query("scan")

    def test_no_service_no_answer_invalid_and_fault_do_not_mean_absent(self):
        for status in (b"", card(), card(2), card(0, 0, valid=[1, 0]), 0x25, None):
            with self.subTest(status=status):
                r = Replay(card=status)
                end = r.run()
                self.assertFalse(end["scan_sent"] or end["empty_confirmed"])
                self.assertNotIn("scan", r.queries)
                self.assertIn("unconfirmed_empty", [e.get("reason") for e in r.log])

    def test_initialization_can_settle_and_late_invalidity_revokes_permission(self):
        r = Replay(card=[0x25, card(0, valid=[0]), card(0), card(0)])
        self.assertTrue(r.run()["empty_confirmed"])
        self.assertEqual(r.queries.count("scan"), 1)
        for update in (card(0), card(2, 0), card(0, 0, valid=[1, 0]), None):
            r = Replay(card=[card(0, 0), card(0, 0), update])
            self.assertFalse(r.run()["scan_sent"])

    def test_present_sim_and_registration_stop_even_if_the_card_changed(self):
        for cards in (card(1, 0), [card(0, 0), card(0, 0), card(0, 1)]):
            r = Replay(card=cards)
            with self.assertRaisesRegex(r.lib["TrialStop"], "unexpected_sim"):
                r.run()
            self.assertNotIn("scan", r.queries)
        r = Replay(serving=field(1, bytes([1, 0, 0, 0, 0])))
        with self.assertRaisesRegex(r.lib["TrialStop"], "unexpected_registration"):
            r.run()
        self.assertNotIn("scan", r.queries)

    def test_offline_or_unavailable_never_sets_mode(self):
        for mode in (field(1, b"\x01"), 0x34, None, [field(1, b"\0")] * 2 + [field(1, b"\3")]):
            r = Replay(mode=mode, signal=0x4a, strength=b"")
            end = r.run()
            self.assertTrue(end["empty_confirmed"])
            self.assertFalse(end["scan_sent"] or end["received_power"])
            self.assertEqual(set(r.queries), {"mode", "card", "serving", "signal", "strength"})

    def test_search_deadline_and_firmware_errors_are_not_zero_results(self):
        for result, label in ((None, "timeout"), (0x34, "qmi_error")):
            r = Replay(scan=result)
            self.assertTrue(r.run()["scan_sent"])
            row, = [i for i in r.log if i["phase"] == "scan"]
            self.assertEqual(row["result"], label)
            self.assertNotIn("count", row)
            self.assertEqual(r.queries.count("scan"), 1)
            if result is None:
                self.assertTrue(300 <= r.sec < 330)
                self.assertGreaterEqual(sum(1 for i in r.log if i["phase"] == "waiting"), 28)
        r = Replay(scan=field(16, b"\0\0"))
        r.run()
        self.assertEqual(next(i["count"] for i in r.log if i["phase"] == "scan"), 0)

    def test_loss_of_usb_or_mission_stops_while_waiting(self):
        for key, error in (("unplug", "supply"), ("lost", "mission_lost")):
            r = Replay(scan=None, **{key: 14})
            with self.assertRaisesRegex(r.lib["TrialStop"], error):
                r.run()
            self.assertEqual(r.queries[-1], "scan")
            self.assertEqual(r.closes, r.txn)
            self.assertLess(r.sec, 15)

    def test_discovery_requires_both_events_and_a_unique_target(self):
        for values, reason in (({"missing_event": True}, "startup_timeout"),
                               ({"target": -errno.EADDRNOTAVAIL}, "services_timeout"),
                               ({"services": 6}, "services_timeout")):
            r = Replay(**values)
            with self.assertRaisesRegex(r.lib["TrialStop"], reason):
                r.run()
            self.assertFalse(r.queries)

    def test_unexpected_transaction_or_malformed_qmi_stops(self):
        r = Replay(card=b"\x10\x12\x00")
        with self.assertRaisesRegex(r.lib["TrialStop"], "qmi_format"):
            r.run()
        self.assertEqual(r.closes, 1)
        r = Replay()
        r.txn = 1
        with self.assertRaisesRegex(r.lib["TrialStop"], "prior_query"):
            r.run()
        self.assertFalse(r.queries)

    def test_qmi_channel_is_local_to_the_controller(self):
        n = load()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            for name in ("slot", "pci", "mhi7", "sahara", "radio"):
                (path / name).mkdir()
            (path / "slot/driver").symlink_to(path / "pci")
            for name, dest in (("SAHARA_EFS", "sahara"), ("X55_IPCR", "radio")):
                directory = path / "mhi7" / ("mhi7_" + name)
                directory.mkdir()
                (directory / "driver").symlink_to(path / dest)
            n.update(SLOT=path / "slot", PCI_DRIVER=path / "pci", SAHARA_DRIVER=path / "sahara",
                     RADIO_DRIVER=path / "radio", status=lambda p: "amss", parse_client=lambda s: {})
            state = n["radio_sample"](path / "mhi7")
            self.assertTrue(state["ipcr_bound"] and state["runtime_bound"])
            with patch.dict(n, RADIO_DRIVER=path / "sahara"):
                with self.assertRaisesRegex(n["TrialStop"], "wrong_driver"):
                    n["radio_sample"](path / "mhi7")
            (path / "mhi7/mhi7_IP_HW0").mkdir()
            with self.assertRaisesRegex(n["TrialStop"], "extra_channels"):
                n["radio_sample"](path / "mhi7")

    def test_driver_text_query_and_eagain(self):
        n = load()
        n["status"] = lambda path: "hello=1 announcements=21 services=7 target=1 sent=3 answers=2 ignored=0\n"
        self.assertEqual(n["radio_status"]()["sent"], 3)
        n["emit"] = Mock()
        for text in ("hello=2", "failed -107\n", "idle", "hello=1 announcements=7 services=7 "
                     "target=1 sent=2 answers=3 ignored=0\n"):
            with patch.dict(n, status=lambda path: text):
                with self.assertRaises(n["TrialStop"]):
                    n["radio_status"]()
        mock = Mock(wraps=os)
        mock.open.return_value = 12
        mock.fstat.return_value = SimpleNamespace(st_uid=0, st_mode=stat.S_IFREG | 0o600)
        mock.read.side_effect = [BlockingIOError(), b"0201002f000000\n", b"untrusted"]
        mock.close.return_value = None
        mock.write.return_value = 5
        for f in ("O_RDONLY", "O_WRONLY", "O_CLOEXEC", "O_NOFOLLOW"):
            setattr(mock, f, getattr(os, f))
        with patch.dict(n, os=mock):
            self.assertIsNone(n["radio_read"]())
            self.assertEqual(n["radio_read"](), bytes.fromhex("0201002f000000"))
            with self.assertRaises(n["TrialStop"]):
                n["radio_read"]()
            n["radio_write"](b"drop\n")
            mock.fstat.return_value.st_mode |= 4
            with self.assertRaisesRegex(n["TrialStop"], "query_mode"):
                n["radio_write"](b"drop\n")
        self.assertEqual(mock.close.call_count, 5)

    def test_three_module_digests_and_no_transport(self):
        n = load()
        self.assertNotIn("run_once", n)
        self.assertFalse(any(s in LIB for s in ("fastboot", "/usr/bin/ssh", "systemctl reboot")))
        candidate = {}
        for row in (ROOT / "metadata/alioth-candidates.sha256").read_text().splitlines():
            digest, file = row.split()
            if file.startswith("out/alioth-x55-radio-v1/") and file.endswith(".ko"):
                candidate[Path(file).name] = digest
        self.assertEqual(n["RADIO_MODULES"], candidate)
        for wrong in ({}, {k: b"mismatch" for k in candidate}, {"mhi_net.ko": b"unexpected"}):
            with self.assertRaises(n["TrialStop"]):
                n["radio_verify"](wrong)
        fixture = {k: k.encode() for k in candidate}
        with patch.dict(n, RADIO_MODULES={k: hashlib.sha256(v).hexdigest() for k, v in fixture.items()}):
            n["radio_verify"](fixture)

    def simulate(self):
        # Reuse the file-backed FAT, sysfs and mount emulation. Swap in the
        # actual radio library before the fixture installs its fake OS calls.
        cls = runpy.run_path(str(ROOT / "tests/test_alioth_cellular_ram.py"))["Handset"]
        env = cls.setUp.__globals__
        env["LIBRARY"] = LIB
        modules = env["MODULES"] = dict(env["MODULES"], **{"alioth_ipcr.ko": b"radio"})
        handset = cls()
        self.addCleanup(handset.doCleanups)
        handset.setUp()
        handset.trial()
        n = handset.g
        n.update(RADIO_MODULES={k: hashlib.sha256(v).hexdigest() for k, v in modules.items()},
                 status=lambda p: "idle\n" if p.name == "link_status" else handset.initial)
        return handset, modules

    def test_three_modules_load_in_order_and_unwind_without_private_output(self):
        for interrupt in (False, True):
            phone, modules = self.simulate()
            replay = Replay()
            phone.g["RadioTrial"] = Mock(return_value=replay.trial)
            if interrupt:
                replay.trial.run = Mock(side_effect=KeyboardInterrupt)
            original = phone.search
            if interrupt:
                with self.assertRaises(KeyboardInterrupt):
                    phone.g["radio_once"](modules)
            else:
                phone.g["radio_once"](modules)
                self.assertTrue(replay.log[-1]["empty_confirmed"])
                self.assertEqual(phone.records[-1]["phase"], "clean")
            self.assertEqual([c[1].name for c in phone.calls if c[0].endswith("/insmod")],
                             [phone.g["CORE_PATH"].name, "alioth_sahara.ko",
                              "alioth_ipcr.ko", "alioth_x55_pci.ko"])
            self.assertEqual(phone.writes, [bytes(phone.ram), original])
            self.assertEqual(phone.search, original)
            self.assertFalse(phone.ram.exists())
            self.assertTrue(phone.marker.exists())
            with self.assertRaises(FileExistsError):
                phone.g["radio_once"](modules)
            self.assertEqual(phone.opens.count("modem_b"), 1)
            for name in phone.g["PARTS"]:
                self.assertEqual(phone.opens.count(name), 1)
                self.assertNotIn(name, str(phone.records))

    def test_loaded_control_or_corrupted_module_never_starts_pci(self):
        phone, modules = self.simulate()
        with self.assertRaisesRegex(phone.stop, "module_integrity"):
            phone.g["radio_once"]({**modules, "alioth_ipcr.ko": b"wrong"})
        phone.put("sys/module/alioth_ipcr/ready", "1")
        with self.assertRaisesRegex(phone.stop, "existing_ipcr"):
            phone.g["radio_once"](modules)
        self.assertFalse(phone.writes or phone.marker.exists())
        self.assertFalse(any(c[0].endswith("/insmod") for c in phone.calls))


if __name__ == "__main__":
    unittest.main()
