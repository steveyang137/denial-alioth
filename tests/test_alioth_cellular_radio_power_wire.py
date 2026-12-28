"""Drive the compiled IPCR gates with the phone library's exact synthetic exchanges."""
import hashlib
import os
from pathlib import Path
import runpy
import shutil
import struct
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "cellular/radio"
BUILD, MOCK = (runpy.run_path(str(Path(__file__).with_name(
    "test_alioth_cellular_radio_power_" + part + ".py"))) for part in ("build", "probe"))
FLAGS = tuple("test-power-wire.c" if item == "test-power-gates.c" else item
              for item in BUILD["FLAGS"])


class Transcript(MOCK["PowerReplay"]):
    def __init__(self, **options):
        super().__init__(**options)
        self.frames = bytearray()
        self.received = None

    def write(self, body):
        if body == b"drop\n":
            raw = self.received or b""
            self.received = None
        else:
            raw = bytes.fromhex(body.decode("ascii"))
        self.frames += struct.pack("<H", len(raw)) + raw
        super().write(body)

    def read(self):
        self.received = super().read()
        return self.received

    def encode(self):
        end = self.run()
        flags = sum(1 << i for i, kind in enumerate(MOCK["ACTIONS"]) if end[kind + "_sent"])
        return struct.pack("<HHH", self.txn, self.answers, flags) + self.frames


def cases(library=MOCK["LIB"]):
    commands = []
    for registration in (MOCK["SEARCHING"], MOCK["NO_SERVICE"]):
        for start in ("SHUTDOWN", "LOW", "OFFLINE", "ONLINE"):
            states = MOCK["MODES"] if start == "SHUTDOWN" else [MOCK[start]] * 2 + [MOCK["ONLINE"]] * 2
            commands.append(Transcript(library=library, mode=states, serving=registration).encode())
    for key in ("lower", "enable", "scan"):
        for value in (52, 83, None):
            commands.append(Transcript(library=library, **{key: value}).encode())
    for opts in ({"card": MOCK["UNKNOWN"]}, {"physical": MOCK["physical"](0, 1)},
                 {"mode": MOCK["mode"](5, locked=1)}, {"mode": MOCK["mode"](6)},
                 {"serving": 74}, {"signal": 74, "strength": b""}):
        commands.append(Transcript(library=library, **opts).encode())
    return struct.pack("<H", len(commands)) + b"".join(commands)


class PowerWire(unittest.TestCase):
    def test_delay_preserves_all_user_and_kernel_exchanges(self):
        self.assertEqual(cases(MOCK["DWELL"]), cases())

    def stage(self, work):
        panel = BUILD["RadioPowerBuild"]().stage(work)
        shutil.copyfile(SRC / "test-power-wire.c", work / "test-power-wire.c")
        (work / "commands").write_bytes(cases())
        return panel

    def test_bundled_gate_matches_sealed_flow_and_control_module(self):
        bundle = runpy.run_path(str(SRC / "bundle_power.py"))
        source = bundle["FLOW"]["flow_library"]()
        self.assertEqual(hashlib.sha256(source.encode()).hexdigest(), bundle["PREVIOUS"])
        state = {}
        exec(bundle["power_library"](), state)
        self.assertIn("PowerTrial", state["pr_once"].__code__.co_names)
        self.assertNotIn("RamTrial", state["pr_once"].__code__.co_names)
        self.assertEqual((state["PR_LIMIT"], state["RAM_LIMIT"]), (405, 131072))
        lines = (ROOT / "metadata/alioth-candidates.sha256").read_text().splitlines()
        pins = {Path(path).name: sha for sha, path in (line.split() for line in lines)
                if path.startswith("out/alioth-x55-radio-power-v1/") and path.endswith(".ko")}
        self.assertEqual(pins, state["RADIO_MODULES"])

    def test_host_control_exchanges(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            self.stage(work)
            subprocess.run(["cc", *FLAGS], check=True, cwd=work, timeout=30)
            result = subprocess.check_output([work / "replay"], input=(work / "commands").read_bytes(),
                                             cwd=work, timeout=15)
            self.assertEqual(result, b"PASS 23 synthetic user and kernel exchanges\n")

    if os.environ.get("ALIOTH_X55_E2E") == "1":
        def test_arm64_control_exchanges(self):
            with tempfile.TemporaryDirectory(dir=ROOT / "build") as tmp:
                work = Path(tmp)
                panel = self.stage(work)
                panel["pinned"](ROOT / "build/host-root/usr/bin/qemu-aarch64",
                                "05656008dd72be1c4bf700ffba54a3c6cdbcbde3b669cb16860f096ef3e5a381")
                panel["sandbox"](work, "--chdir", "/stage", "/usr/bin/aarch64-linux-gnu-gcc",
                                 "-static", *FLAGS)
                panel["sandbox"](work, "--chdir", "/stage", "/usr/bin/bash", "-euc",
                                 "qemu-aarch64 ./replay < commands > result")
                self.assertEqual((work / "result").read_text(), "PASS 23 synthetic user and kernel exchanges\n")


if __name__ == "__main__":
    unittest.main()
