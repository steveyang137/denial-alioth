"""Synthetic UIM/DMS/NAS replay for the separate empty-tray candidate."""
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
GATES = runpy.run_path(str(Path(__file__).with_name("test_alioth_cellular_radio_pr_gates.py")))
FLAGS = tuple("test-empty-tray.c" if arg == "test-pr-gates.c" else arg for arg in GATES["FLAGS"])
EXPECTED = """\
PASS seven reads and exactly one fixed online request format
PASS ordered two-sample gate, partial groups and stale mode
PASS both logical combinations per slot, optional validity and intact replies
PASS per-slot state, reason, application count, validity, malformed and failed replies
PASS NO_ATR alone cannot authorize, both physical slots and zero ID lengths required
PASS NO_ATR cannot override a mode restriction or an unsupported mode
PASS all offline mask bits, hardware restriction, malformed TLVs and modes
PASS single online attempt, two fresh confirmations and single search
PASS interrupted third group drops prior permission and rejects late replies
PASS failed acknowledgements and timed-out attempts remain spent
PASS one enable, fresh observations, expired groups, late replies and one online scan
PASS 24 total transactions and 10 outstanding requests per service
"""


class RadioTray(unittest.TestCase):
    def sources(self, work):
        with patch.object(sys, "path", sys.path.copy()):
            runpy.run_path(str(RADIO / "build_tray.py"))["tray_sources"](work)

    def test_only_logical_predicate_differs_from_iid3(self):
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            old, new = Path(a), Path(b)
            with patch.object(sys, "path", sys.path.copy()):
                runpy.run_path(str(RADIO / "build_iid3.py"))["iid3_sources"](old)
            self.sources(new)
            names = {"ipcr-wire.h", "pr-gates.h", "pr-transport.h", "alioth_ipcr.c"}
            self.assertEqual({f.name for f in new.iterdir()}, names)
            for name in names - {"ipcr-wire.h"}:
                self.assertEqual((old / name).read_bytes(), (new / name).read_bytes(), name)
            original = (old / "ipcr-wire.h").read_bytes()
            current = (new / "ipcr-wire.h").read_bytes()
            self.assertNotEqual(original, current)
            self.assertTrue(current.startswith(original[:original.index(b"/* Check the two scan")]))
            self.assertTrue(current.endswith(original[original.index(b"} else if (card && tag == 0x12)") :]))
            start = b"static bool ipcr_prereq("
            end = b"} else if (card && tag == 0x10)"
            self.assertEqual(original[original.index(start):original.index(end)],
                             current[current.index(start):current.index(end)])

    def stage(self, work):
        self.sources(work)
        # Copy only test helpers, leaving the candidate headers untouched.
        with tempfile.TemporaryDirectory() as tmp:
            fixture = Path(tmp)
            panel = GATES["RadioPrGates"]().stage(fixture)
            for name in ("fixture.inc", "test-pr-gates.c"):
                shutil.copyfile(fixture / name, work / name)
        shutil.copyfile(RADIO / "test-empty-tray.c", work / "test-empty-tray.c")
        return panel

    def test_host_tray_gates(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            self.stage(work)
            subprocess.run(["cc", *FLAGS], cwd=work, check=True, timeout=30)
            self.assertEqual(subprocess.check_output([work / "replay"], cwd=work,
                                                     text=True, timeout=10), EXPECTED)

    if os.environ.get("ALIOTH_X55_E2E") == "1":
        def test_arm64_tray_gates(self):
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
