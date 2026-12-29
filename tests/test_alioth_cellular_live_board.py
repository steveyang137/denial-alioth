"""Exercise the daily controller callbacks without an endpoint or a firmware file."""
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
LIVE = runpy.run_path(str(ROOT / "cellular/live/build.py"))
BOARD = LIVE["BOARD"]


class LiveBoard(unittest.TestCase):
    def test_pm_callbacks(self):
        src = LIVE["daily_controller"]((ROOT / "cellular/start/controller.c").read_text())

        def section(start, end):
            return src[src.index(start):src.index(end)]

        with tempfile.TemporaryDirectory(dir=ROOT / "build") as tmp:
            work = Path(tmp)
            for name in ("test-pm.c", "pm.h"):
                shutil.copyfile(BOARD / name, work / name)
            (work / "controller.inc").write_text("\n".join([
                section("enum trial_stage {", "static ssize_t boot_status_show"),
                section("static void trial_status(", "static int trial_probe("),
                section('#include "pm.h"', "static struct pci_driver alioth_x55_driver"),
            ]))
            flags = ["-std=gnu11", "-O2", "-Wall", "-Wextra", "-Werror", "-Wno-unused-parameter",
                     "test-pm.c", "-o", "pm"]
            expected = "PASS 1024 M3 cycles, busy, lost link, reset, shutdown and hibernation\n"
            subprocess.run(["cc", *flags], cwd=work, timeout=20, check=True)
            self.assertEqual(subprocess.check_output([work / "pm"], timeout=10, text=True), expected)
            if os.environ.get("ALIOTH_X55_E2E") == "1":
                panel = LIVE["PANEL"]
                panel["pinned"](ROOT / "build/host-root/usr/bin/qemu-aarch64",
                                "05656008dd72be1c4bf700ffba54a3c6cdbcbde3b669cb16860f096ef3e5a381")
                panel["sandbox"](work, "--chdir", "/stage", "/usr/bin/aarch64-linux-gnu-gcc",
                                 "-static", *flags)
                panel["sandbox"](work, "--chdir", "/stage", "/usr/bin/bash", "-euc",
                                 "qemu-aarch64 ./pm > result")
                self.assertEqual((work / "result").read_text(), expected)

    def test_guest_route_and_cleanup_evidence(self):
        for mode in ("ok", "msi", "voltage", "mismatch"):
            kind = "msix" if mode == "ok" else "msi"
            if mode in ("ok", "msi"):
                steps = ["PASS guest same-ID generic unbound before dedicated probe",
                         f"PASS allocated four translated guest MSI vectors, mode={kind}",
                         f"PASS guest GIC routed four IRQs, mode={kind}, source=pending",
                         "PASS guest MSI released", "PASS guest same-ID generic unbound after dedicated removal",
                         "PASS boot-time binding and IRQ teardown",
                         "PASS phone stack refused virtual PCI"]
            else:
                steps = ["PASS wrong supply rejected" if mode == "voltage" else "PASS foreign endpoint unbound"]
            steps = ["PASS refuses wrong board or missing opt-in", *steps, "PASS live guest complete",
                     "reboot: Power down"]
            log = "\n".join(steps) + "\n"
            bad = re.compile("FAIL VM|Kernel panic")
            LIVE["verify_log"](log, mode, bad)
            for step in steps:
                for replacement in ("", step + "\n" + step):
                    with self.subTest(mode=mode, step=step), self.assertRaises(ValueError):
                        LIVE["verify_log"](log.replace(step, replacement), mode, bad)
            for fault in ("WARNING:", "Call trace:", "IOMMU fault", "unbalanced", "FAIL VM",
                          "Kernel panic", "PASS guest GIC routed four IRQs, mode=msi, source=pending"):
                with self.subTest(mode=mode, fault=fault), self.assertRaises(ValueError):
                    LIVE["verify_log"](log + fault, mode, bad)


if __name__ == "__main__":
    unittest.main()
