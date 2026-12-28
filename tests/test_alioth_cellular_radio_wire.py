"""Exercise the K40 IPCR driver's actual wire logic without a device or socket."""
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
RADIO = ROOT / "cellular/radio"
FLAGS = ("-std=gnu11", "-Wall", "-Wextra", "-Werror", "-Wno-unused-parameter",
         "-O2", "test-ipcr.c", "-o", "replay")
EXPECTED = """\
PASS HELLO, v1/v3 framing, malformed packets and disconnect
PASS service ownership, instance selection, ambiguity, deletion and capacity
PASS six header-only queries across 196608 service/message combinations
PASS no-card and online gates, prerequisite refresh, timeout, one scan and clear
PASS optional UIM validity, count, values and duplicates
PASS reply identity, late and duplicate transactions, payload bounds and ACK
PASS per-service flow control and total query limit
PASS MHI binding, one probe, queue setup, initial failures and ownership
PASS sysfs access, service traffic, withdrawal and reset during a request
PASS MHI submit, completion, overflow, disconnect and removal interleavings
"""


class RadioWire(unittest.TestCase):
    @staticmethod
    def stage(work):
        for name in ("ipcr-wire.h", "test-ipcr.c"):
            shutil.copyfile(RADIO / name, work / name)
        # Only omit the kernel includes, sysfs descriptors and registration.
        # The callback bodies and their shared state are compiled verbatim.
        source = (RADIO / "alioth_ipcr.c").read_text()
        callbacks = source[source.index("#define RADIO_RX"):source.index("static struct driver_attribute")]
        callbacks += source[source.index("static int radio_probe("):
                            source.index("static const struct mhi_device_id radio_channels")]
        (work / "callbacks.inc").write_text(callbacks)

    def test_host_wire_state_machine(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            self.stage(work)
            subprocess.run(["cc", *FLAGS], cwd=work, check=True, timeout=20)
            self.assertEqual(subprocess.check_output([work / "replay"], cwd=work,
                                                     text=True, timeout=10), EXPECTED)

    if os.environ.get("ALIOTH_X55_E2E") == "1":
        def test_arm64_wire_state_machine(self):
            with patch.object(sys, "path", sys.path.copy()):
                panel = runpy.run_path(str(ROOT / "scripts/build-alioth-panel120.py"))
            panel["pinned"](ROOT / "build/host-root/usr/bin/qemu-aarch64",
                            "05656008dd72be1c4bf700ffba54a3c6cdbcbde3b669cb16860f096ef3e5a381")
            with tempfile.TemporaryDirectory(dir=ROOT / "build") as tmp:
                work = Path(tmp)
                self.stage(work)
                panel["sandbox"](work, "--chdir", "/stage", "/usr/bin/aarch64-linux-gnu-gcc",
                                 "-static", *FLAGS)
                panel["sandbox"](work, "--chdir", "/stage", "/usr/bin/bash", "-euc",
                                 "qemu-aarch64 ./replay > result")
                self.assertEqual((work / "result").read_text(), EXPECTED)


if __name__ == "__main__":
    unittest.main()
