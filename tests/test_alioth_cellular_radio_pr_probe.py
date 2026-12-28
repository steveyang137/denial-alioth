"""Exercise the second control trial with a fake clock and no devices or SIM."""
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
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
RADIO = ROOT / "cellular/radio"
PR = runpy.run_path(str(RADIO / "bundle_pr.py"))
LIB = PR["pr_library"]()
OLD = runpy.run_path(str(Path(__file__).with_name("test_alioth_cellular_radio_probe.py")))
field, card = OLD["field"], OLD["card"]


def physical(*states):
    slots = [struct.pack("<IIBB", state, 1, i, 0) for i, state in enumerate(states)]
    return field(16, bytes([len(slots)]) + b"".join(slots))


def mode(value, mask=0, locked=0):
    return field(1, bytes([value])) + field(16, struct.pack("<H", mask)) + field(17, bytes([locked]))


class ConfigTrial(OLD["Replay"]):
    def __init__(self, **options):
        super().__init__(**options)
        env = {}
        exec(LIB, env)
        for key in ("controller", "radio_sample", "radio_status", "drain", "supply",
                    "radio_write", "radio_read", "emit", "time"):
            env[key] = self.lib[key]
        self.lib = env
        self.reads, self.requests, self.packets = [], [], []
        env.update(pr_receive=self.receive, pr_send=lambda t, p: self.packets.append((t, p)),
                   pr_read=self.read_file)
        self.dataset = {"so/example.mbn": (11, (), None)}
        self.service = env["PrService"](None, self.dataset)
        self.trial = env["PrTrial"]([], 0, self.service)

    def receive(self):
        return self.requests.pop(0) if self.sec >= 2.55 and self.requests else None

    def read_file(self, reader, files, path, offset, length):
        self.reads.append(path)
        return b"PUBLIC-DATA"[offset:offset + length]

    def write(self, body):
        if body == b"drop\n":
            super().write(body)
            return
        msg = bytes.fromhex(body.decode("ascii"))
        if len(msg) == 8 and (msg[0], msg[4]) not in ((11, 0x47), (2, 0x2e)):
            return super().write(body)
        self.txn += 1
        if msg == b"\x0b" + self.lib["qmi_physical_request"](self.txn):
            kind = "physical"
            value = self.options.get(kind, physical(1, 1))
        else:
            assert msg == b"\x02" + self.lib["qmi_online_request"](self.txn)
            kind = "enable"
            value = self.options.get(kind, b"")
        self.queries.append(kind)
        if isinstance(value, list):
            value = value[min(len(value), self.queries.count(kind)) - 1]
        if value is None:
            return
        reply = (field(2, struct.pack("<HH", 1, value)) if isinstance(value, int)
                 else OLD["OK"] + value)
        self.response = b"\2" + msg[2:6] + struct.pack("<H", len(reply)) + reply

    def run(self):
        try:
            self.trial.run()
        finally:
            self.service.close()
        assert self.txn <= 24 and self.txn == self.closes
        assert self.queries.count("physical") + self.queries.count("card") <= 10
        return next(row for row in self.log if row["phase"] == "finished")


class ConfigProbe(unittest.TestCase):
    def test_only_files_requested_over_the_private_channel(self):
        r = ConfigTrial()
        r.requests += [b"\1\0\1/readonly/firmware/image/modem_pr/so/example.mbn\0octet\0",
                       b"\1\0\4\0\1", b"\2\0\2/readwrite/data\0octet\0"]
        row = r.run()
        self.assertTrue(row["scan_sent"] and row["empty_confirmed"] and row["received_power"])
        self.assertFalse(row["enable_sent"])
        self.assertEqual(r.reads, ["so/example.mbn"])
        self.assertEqual(r.packets[:2], [(1, b"\0\3\0\1PUBLIC-DATA"), (1, b"")])
        self.assertEqual(r.packets[2][1][:2], b"\0\5")
        self.assertEqual(r.log[-1]["data_bytes"], 11)
        self.assertEqual(r.log[-1]["completed"], 1)
        self.assertTrue(r.service.closed)
        for secret in ("example.mbn", "PUBLIC-DATA", "SECRET", "/readwrite"):
            self.assertNotIn(secret, json.dumps(r.log))

    def test_one_normal_enable_then_two_fresh_samples(self):
        r = ConfigTrial(mode=[mode(1), mode(1), mode(0), mode(0)])
        row = r.run()
        self.assertTrue(row["scan_sent"] and row["enable_sent"])
        self.assertEqual(r.queries.count("enable"), 1)
        self.assertEqual(r.queries.count("scan"), 1)
        before, after = r.queries.index("enable"), r.queries.index("scan")
        self.assertEqual(r.queries[:6], ["card", "physical", "mode"] * 2)
        self.assertEqual(r.queries[before + 1:after], ["card", "physical", "mode"] * 2 + ["serving"])
        with self.assertRaises(r.lib["TrialStop"]):
            r.trial.query("enable")

    def test_slow_start_with_ten_uim_observations_and_24_requests(self):
        r = ConfigTrial(mode=[mode(3)] * 3 + [mode(0)], physical=[None, physical(1, 1)])
        row = r.run()
        self.assertTrue(row["enable_sent"] and row["scan_sent"])
        self.assertEqual((row["sent"], row["answers"]), (24, 23))

    def test_unconfirmed_empty_or_restrictions_never_enable_or_scan(self):
        for args in (dict(physical=physical(1)), dict(physical=physical(1, 0)),
                     dict(physical=0x5e), dict(card=card(2, 2)), dict(card=card(0, 0, valid=[0, 1])),
                     dict(mode=mode(3, 4)), dict(mode=mode(3, locked=1)), dict(mode=mode(6)),
                     dict(mode=[mode(0, 1), mode(0)]), dict(mode=mode(2))):
            with self.subTest(options=args):
                r = ConfigTrial(**{"mode": mode(3), **args})
                end = r.run()
                self.assertFalse(end["enable_sent"] or end["scan_sent"])

    def test_reported_physical_card_aborts_before_any_change(self):
        r = ConfigTrial(physical=physical(1, 2))
        with self.assertRaisesRegex(r.lib["TrialStop"], "unexpected_sim"):
            r.run()
        self.assertEqual(r.queries, ["card", "physical"])
        self.assertTrue(r.service.closed)

    def test_absence_is_not_assumed_after_mode_change(self):
        for options in (dict(enable=None), dict(enable=0x34), dict(mode=mode(3)),
                        dict(physical=[physical(1, 1)] * 3 + [None]),
                        dict(card=[card(0, 0)] * 2 + [card(2, 2)])):
            r = ConfigTrial(**{"mode": [mode(3), mode(3), mode(0)], **options})
            end = r.run()
            self.assertTrue(end["enable_sent"])
            self.assertFalse(end["scan_sent"])
            self.assertEqual(r.queries.count("enable"), 1)

    def test_malformed_inputs_and_loss_of_power_close_the_service(self):
        for options, code in (({"physical": field(16, b"\2\1")}, "qmi_format"),
                              ({"scan": None, "unplug": 24}, "supply")):
            r = ConfigTrial(**options)
            with self.assertRaisesRegex(r.lib["TrialStop"], code):
                r.run()
            self.assertTrue(r.service.closed)
            self.assertEqual(r.txn, r.closes)
        r = ConfigTrial()
        r.requests.append(b"\1\0\1/readonly/firmware/image/modem_pr/so/example.mbn\0octet\0")
        r.lib["pr_read"] = Mock(side_effect=ValueError("changed"))
        with self.assertRaisesRegex(ValueError, "verified read failed"):
            r.run()
        self.assertFalse(r.queries)
        self.assertTrue(r.service.closed)

    def test_original_observations_do_not_resolve_to_a_successful_scan(self):
        r = ConfigTrial(mode=mode(3), card=card(2, 2), signal=74, strength=b"")
        row = r.run()
        self.assertFalse(row["scan_sent"] or row["enable_sent"] or row["received_power"])
        self.assertEqual([i["error_name"] for i in r.log if i["phase"] == "signal"],
                         ["information_unavailable"] * 2)

    def test_booting_then_two_physical_absences_with_no_atr_never_enables(self):
        # Synthetic equivalents of the last trial's redacted states. Neither
        # invalid flags nor a logical no-ATR error provide a joint absence.
        no_atr = field(16, bytes(8) + bytes([2]) + bytes([2, 0, 0, 0, 3, 0]) * 2)
        r = ConfigTrial(card=[card(0, 0, valid=[0, 0]), no_atr],
                        physical=[physical(0, 0), physical(1, 1)],
                        mode=field(1, b"\3"), signal=74, strength=b"")
        r.requests.extend([b"\1\0\2example\0octet\0"] * 15)
        end = r.run()
        self.assertEqual((end["sent"], end["answers"]), (21, 21))
        self.assertFalse(end["enable_sent"] or end["scan_sent"] or end["empty_confirmed"])
        actual = json.loads((ROOT / "tests/fixtures/k40-x55-radio-iid3.json").read_text())
        for phase in ("card", "physical", "mode", "skipped", "finished", "pr_final"):
            def values(rows):
                return [{k: v for k, v in row.items() if k not in ("utc", "ms", "charge", "temp_decic")}
                        for row in rows if row["phase"] == phase]
            self.assertEqual(values(r.log), values(actual["reports"]))
        self.assertFalse(r.reads)

    def test_maximum_packet_is_split_into_five_ordered_fragments(self):
        # ConfigTrial replaces pr_send itself. Keep the real fragmenter here.
        n = {}
        exec(LIB, n)
        writes = []
        n["os"] = Mock(O_WRONLY=os.O_WRONLY, O_CLOEXEC=os.O_CLOEXEC, O_NOFOLLOW=os.O_NOFOLLOW)
        n["os"].open.return_value = 7
        def record(fd, data):
            self.assertEqual(fd, 7)
            self.assertLess(len(data), 4096)
            writes.append(bytes.fromhex(data.decode()))
            return len(data)
        n["os"].write.side_effect = record
        n["pr_send"](4, b"\0\3\0\1" + bytes(8192))
        n["pr_send"](4, b"")
        self.assertEqual([struct.unpack("<BBH", b[:4]) for b in writes],
                         [(4, 1, 0), (4, 1, 2000), (4, 1, 4000),
                          (4, 1, 6000), (4, 2, 8000), (4, 0, 0)])
        self.assertEqual(b"".join(b[4:] for b in writes), b"\0\3\0\1" + bytes(8192))
        self.assertEqual(n["os"].close.call_count, 6)

    def test_real_staging_helpers_unwind_with_configuration_errors(self):
        cls = runpy.run_path(str(ROOT / "tests/test_alioth_cellular_ram.py"))["Handset"]
        env = cls.setUp.__globals__
        env["LIBRARY"] = LIB
        modules = env["MODULES"] = dict(env["MODULES"], **{"alioth_ipcr.ko": b"radio"})
        phone = cls()
        self.addCleanup(phone.doCleanups)
        phone.setUp()
        phone.trial()
        old = phone.search
        r = ConfigTrial()
        @contextmanager
        def prepare():
            yield None, r.dataset
        ctor = Mock(return_value=r.trial)
        r.trial.run = Mock(side_effect=ValueError("verified read failed"))
        phone.g.update(RADIO_MODULES={k: hashlib.sha256(v).hexdigest() for k, v in modules.items()},
                       status=lambda p: "idle\n" if p.name == "link_status" else phone.initial,
                       pr_protect=Mock(), pr_prepare=prepare, pr_endpoint=Mock(), pr_receive=lambda: None,
                       PrTrial=ctor, PrService=Mock(return_value=r.service))
        with self.assertRaisesRegex(ValueError, "verified read failed"):
            phone.g["pr_once"](modules)
        self.assertTrue(r.service.closed)
        self.assertFalse(phone.ram.exists())
        self.assertEqual(old, phone.search)
        self.assertTrue(phone.marker.exists())
        with self.assertRaises(FileExistsError):
            phone.g["pr_once"](modules)

    def test_release_uses_only_the_control_module_variant(self):
        n = ConfigTrial().lib
        self.assertNotIn("radio_once", n)
        self.assertNotIn("run_once", n)
        files = {}
        for row in (ROOT / "metadata/alioth-candidates.sha256").read_text().splitlines():
            digest, name = row.split()
            if name.startswith("out/alioth-x55-radio-pr-v1/") and name.endswith(".ko"):
                files[Path(name).name] = digest
        self.assertEqual(files, n["RADIO_MODULES"])
        first = json.loads((ROOT / "tests/fixtures/k40-x55-radio.json").read_text())
        self.assertEqual([name for name, sha in files.items() if first["modules_sha256"][name] != sha],
                         ["alioth_ipcr.ko"])

    if os.environ.get("ALIOTH_X55_E2E") == "1":
        def test_two_builds_and_four_guests(self):
            subprocess.run([sys.executable, "-IB", RADIO / "build_pr.py", "--check"],
                           cwd=ROOT, check=True, timeout=420)


if __name__ == "__main__":
    unittest.main()
