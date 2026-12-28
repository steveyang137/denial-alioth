"""Exercise the opt-in radio configuration driver with synthetic frames only."""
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
         "-O2", "test-pr-gates.c", "-o", "replay")
EXPECTED = """\
PASS seven reads and exactly one fixed online request format
PASS ordered two-sample gate, partial groups and stale mode
PASS logical validity, physical status, both slots, errors and ID lengths
PASS all offline mask bits, hardware restriction, malformed TLVs and modes
PASS single online attempt, two fresh confirmations and single search
PASS interrupted third group drops prior permission and rejects late replies
PASS failed acknowledgements and timed-out attempts remain spent
"""


class RadioPrGates(unittest.TestCase):
    def stage(self, work):
        with patch.object(sys, "path", sys.path.copy()):
            build = runpy.run_path(str(RADIO / "build_pr.py"))
        build["pr_sources"](work)
        self.assertIn('#include "pr-gates.h"', (work / "ipcr-wire.h").read_text())
        self.assertEqual((work / "pr-gates.h").read_bytes(), (RADIO / "pr-gates.h").read_bytes())
        # Reuse the original peer and packet fixture, excluding its v1
        # transmit function. Never substitute a reimplementation of the gates.
        source = (RADIO / "test-ipcr.c").read_text()
        fixture = source[:source.index("static int send_cmd(")]
        fixture += source[source.index("static u32 answer("):source.index("static void expect_hello(")]
        self.assertIn('#include "ipcr-wire.h"', fixture)
        (work / "fixture.inc").write_text(fixture)
        shutil.copyfile(RADIO / "test-pr-gates.c", work / "test-pr-gates.c")
        return build["STACK"]["PANEL"]

    def test_host_prerequisite_and_one_shot_gates(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            self.stage(work)
            subprocess.run(["cc", *FLAGS], cwd=work, check=True, timeout=20)
            self.assertEqual(subprocess.check_output([work / "replay"], cwd=work,
                                                     text=True, timeout=10), EXPECTED)

    if os.environ.get("ALIOTH_X55_E2E") == "1":
        def test_arm64_prerequisite_and_one_shot_gates(self):
            with tempfile.TemporaryDirectory(dir=ROOT / "build") as tmp:
                work = Path(tmp)
                panel = self.stage(work)
                panel["pinned"](ROOT / "build/host-root/usr/bin/qemu-aarch64",
                                "05656008dd72be1c4bf700ffba54a3c6cdbcbde3b669cb16860f096ef3e5a381")
                panel["sandbox"](work, "--chdir", "/stage", "/usr/bin/aarch64-linux-gnu-gcc",
                                 "-static", *FLAGS)
                panel["sandbox"](work, "--chdir", "/stage", "/usr/bin/bash", "-euc",
                                 "qemu-aarch64 ./replay > result")
                self.assertEqual((work / "result").read_text(), EXPECTED)


if __name__ == "__main__":
    unittest.main()
