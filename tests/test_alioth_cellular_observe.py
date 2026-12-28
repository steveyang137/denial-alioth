"""Only synthetic uevents, file notifications and prepared status records."""
from pathlib import Path
import runpy
import struct
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
BUNDLE = runpy.run_path(str(ROOT / "cellular/firmware/bundle.py"))
PARENT = b"/devices/platform/soc/0002:00:00.0/0002:01:00.0"


def record(requested, ended, *, last=8, error="none"):
    return (f"sbl=1 amss=1 requested={sum(1 << n for n in requested):016x} "
            f"ended={sum(1 << n for n in ended):016x} last={last} unknown=0 error={error}\n")


def opened(name):
    value = name.encode().ljust(32, b"\0")
    return struct.pack("=iIII", 1, 0x20, 0, len(value)) + value


def event(parent, env, name=b"mhi2"):
    path = parent + b"/" + name
    return b"\0".join((b"change@" + path, b"ACTION=change", b"DEVPATH=" + path, b"EXEC_ENV=" + env, b""))


class TestObserve(unittest.TestCase):
    def setUp(self):
        self.ns = {}
        exec(compile(BUNDLE["trial_library"](), "trial", "exec"), self.ns)
        self.stop = self.ns["TrialStop"]
        self.ids = {6, 8, 16, 17, 20, 34, 38}
        self.sample = dict(self.ns["parse_client"](record(self.ids, self.ids)),
                           driver="amss", cached="amss", runtime_bound=True)

    def test_only_target_controller_events(self):
        parse = self.ns["decode_event"]
        self.assertEqual(parse(event(PARENT, b"SECONDARY BOOTLOADER"), PARENT), ("mhi2", "sbl"))
        self.assertEqual(parse(event(PARENT, b"MISSION MODE"), PARENT), ("mhi2", "amss"))
        self.assertIsNone(parse(event(PARENT + b"0", b"MISSION MODE"), PARENT))
        self.assertIsNone(parse(event(PARENT, b"MISSION MODE", b"mhi2_SAHARA_EFS"), PARENT))
        self.assertEqual(parse(event(PARENT, b"WLAN FIRMWARE"), PARENT), ("mhi2", "unexpected"))
        with self.assertRaises(self.stop):
            parse(event(PARENT, b"MISSION MODE") + b"EXEC_ENV=MISSION MODE\0", PARENT)

    def test_event_source_and_sequence(self):
        ctrl = Path("/sys" + PARENT.decode()) / "mhi2"
        bus = Mock()
        phases = []
        sequence = [event(PARENT, b"MISSION MODE"), event(PARENT, b"SECONDARY BOOTLOADER"),
                    event(PARENT, b"MISSION MODE"), event(PARENT, b"MISSION MODE")]
        bus.recvfrom.side_effect = [(s, (int(i == 0), 1)) for i, s in enumerate(sequence)]
        with self.assertRaises(self.stop):
            self.ns["drain"](bus, None, ctrl, phases, set())
        self.assertEqual(phases, ["sbl", "amss"])

    def test_file_opens_are_bounded_and_named(self):
        parse = self.ns["file_events"]
        buf = b"".join(opened(name) for name in self.ns["IMAGE_IDS"])
        self.assertEqual(parse(buf), self.ns["IDENTIFIERS"])
        self.assertEqual(parse(opened("sbl1.mbn") * 2), {21})
        for invalid in (buf[:-1], opened("xbl_cfg.elf"), struct.pack("=iIII", -1, 0x4000, 0, 0)):
            with self.assertRaises(self.stop):
                parse(invalid)

    def test_no_progress_from_unexpected_ids_or_status(self):
        for invalid in (record({6, 8}, {6, 8, 20}), record({8, 60}, {8}), record({6}, {6}),
                        record({8}, {8}, error="text"), record({8}, {8}).replace("sbl=1", "sbl=2")):
            with self.assertRaises(self.stop):
                self.ns["parse_client"](invalid)

    def test_no_early_success(self):
        ready = self.ns["ready_amss"]
        files = self.ids | {21}
        self.assertTrue(ready(self.sample, files))
        for change in (dict(cached="sbl"), dict(driver="bhi"), dict(sbl=0), dict(amss=0),
                       dict(runtime_bound=False), dict(unknown=26), dict(error="transfer"),
                       dict(ended=[6]), dict(requested=[6], ended=[6])):
            self.assertFalse(ready(self.sample | change, files), change)
        for missing in files:
            self.assertFalse(ready(self.sample, files - {missing}))

    def watch(self, states, times):
        output = []
        def advance(_bus, _fd, _ctrl, phases, files):
            phases[:] = ["sbl", "amss"]
            files.update(self.ids | {21})
        timer = Mock()
        timer.monotonic.side_effect = times
        mocks = dict(time=timer, sample=Mock(side_effect=states), controller=lambda: object(),
                     drain=advance, emit=lambda **v: output.append(v), supply=lambda: {"temp_decic": 300})
        with patch.dict(self.ns, mocks):
            self.ns["observe"]((None, None), 0)
        return output

    def test_stability_timeout_and_failure(self):
        output = self.watch([self.sample] * 3, [1.0, 2.5, 3.1])
        self.assertEqual([r["phase"] for r in output], ["transfer", "mission"])
        self.assertGreaterEqual(output[-1]["stable_ms"], 2000)
        for key, value in (("driver", "failed"), ("cached", "firmware_error"),
                           ("runtime_bound", False), ("error", "queue")):
            with self.assertRaises(self.stop):
                self.watch([self.sample, self.sample | {key: value}], [1, 1.5])
        with self.assertRaisesRegex(self.stop, "startup_timeout"):
            self.watch([self.sample | {"driver": "bhi"}], [1, 66])


if __name__ == "__main__":
    unittest.main()
