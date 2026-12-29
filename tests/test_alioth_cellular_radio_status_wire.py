"""Exercise the status trial's actual phone bytes against the pinned IPCR gates."""
import os
from pathlib import Path
import runpy
import shutil
import struct
import subprocess
import tempfile
import unittest
from unittest.mock import patch


HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
WIRE = runpy.run_path(str(HERE / "test_alioth_cellular_radio_power_wire.py"))
POWER, FLAGS = WIRE["MOCK"], WIRE["FLAGS"]


def recorded_status():
    # Install the existing byte recorder as the base for the unmodified
    # StatusReplay. Keep its real clock, file publication and cleanup hooks.
    load = runpy.run_path

    def with_recorder(path, *args, **kwargs):
        if Path(path) == HERE / "test_alioth_cellular_radio_power_probe.py":
            return dict(POWER, PowerReplay=WIRE["Transcript"])
        return load(path, *args, **kwargs)

    with patch.object(runpy, "run_path", with_recorder):
        return load(str(HERE / "test_alioth_cellular_radio_status_probe.py"))


STATUS = recorded_status()


class StatusWire(unittest.TestCase):
    def commands(self, root):
        commands = []
        pair = POWER["PAIR"] + ["serving"]
        full = pair + ["lower"] + pair + ["enable"] + pair + ["signal", "serving", "signal", "strength"]

        def record(expected, published, **options):
            r = STATUS["StatusReplay"](root, **options)
            frame = r.encode()
            count, replies, flags = struct.unpack_from("<HHH", frame)
            self.assertEqual(r.queries, expected)
            self.assertEqual((count, replies), (len(expected), r.answers))
            self.assertEqual(flags, int("lower" in expected) + 2 * int("enable" in expected))
            self.assertEqual(len(r.snapshots), published)
            self.assertEqual(r.rows("status"), [dict(phase="status", cleared=True, drawn=0,
                                                    published=published)])
            self.assertFalse(r.area.exists())
            commands.append(frame)

        # 5 -> 1 -> 0 uses all 27 requests. Swap the two fresh LTE serving
        # states as well to test both permitted NAS registration values.
        record(full, 2)
        record(full, 2, serving=STATUS["SERVING"][:2] + [STATUS["IDLE"], STATUS["SEARCHING"]])
        for initial in ("LOW", "OFFLINE", "ONLINE"):
            modes = [POWER[initial]] * 2 + [POWER["ONLINE"]] * 2
            tail = full[16:] if initial == "ONLINE" else full[15:]
            record(pair + tail, 2, mode=modes, serving=STATUS["SERVING"][1:])

        for error in (None, 74, 69):
            record(full[:8], 0, lower=error)
            record(full[:16], 0, enable=error)
            record(full[:23], 0, serving=STATUS["SERVING"][:2] + [error])
            record(full[:24], 0, signal=error)
            record(full[:25], 1, serving=STATUS["SERVING"][:3] + [error])
            record(full[:26], 1, signal=[STATUS["signal"](-78), error])
            record(full, 1, strength=error)
        record(full[:23], 0, physical=[POWER["physical"](1, 1)] * 5 + [POWER["physical"](0, 1)])
        record(full[:23], 0, mode=POWER["MODES"][:5] + [POWER["mode"](0, locked=1)])
        record(full[:23], 0, serving=STATUS["SERVING"][:2] + [POWER["SEARCHING"]])
        record(full[:24], 0, signal=STATUS["signal"](-141))
        record(full[:26], 1, signal=[STATUS["signal"](-78), b""])
        record(full, 1, strength=b"")
        return struct.pack("<H", len(commands)) + b"".join(commands), len(commands)

    def stage(self, work):
        panel = WIRE["BUILD"]["RadioPowerBuild"]().stage(work)
        shutil.copyfile(WIRE["SRC"] / "test-power-wire.c", work / "test-power-wire.c")
        data, count = self.commands(work)
        (work / "commands").write_bytes(data)
        return panel, f"PASS {count} synthetic user and kernel exchanges\n"

    def test_host_status_exchanges(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            _, expected = self.stage(work)
            subprocess.run(["cc", *FLAGS], check=True, cwd=work, timeout=30)
            result = subprocess.check_output([work / "replay"], input=(work / "commands").read_bytes(),
                                             cwd=work, timeout=15)
            self.assertEqual(result, expected.encode("ascii"))

    if os.environ.get("ALIOTH_X55_E2E") == "1":
        def test_arm64_status_exchanges(self):
            with tempfile.TemporaryDirectory(dir=ROOT / "build") as tmp:
                work = Path(tmp)
                panel, expected = self.stage(work)
                panel["pinned"](ROOT / "build/host-root/usr/bin/qemu-aarch64",
                                "05656008dd72be1c4bf700ffba54a3c6cdbcbde3b669cb16860f096ef3e5a381")
                panel["sandbox"](work, "--chdir", "/stage", "/usr/bin/aarch64-linux-gnu-gcc",
                                 "-static", *FLAGS)
                panel["sandbox"](work, "--chdir", "/stage", "/usr/bin/bash", "-euc",
                                 "qemu-aarch64 ./replay < commands > result")
                self.assertEqual((work / "result").read_text(), expected)


if __name__ == "__main__":
    unittest.main()
