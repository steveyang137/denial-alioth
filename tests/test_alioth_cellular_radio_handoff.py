"""Replay WRQ refusal and the next RRQ against the pinned empty-tray transport."""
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
TRANSPORT = runpy.run_path(str(Path(__file__).with_name("test_alioth_cellular_radio_pr_transport.py")))
FLAGS = tuple("test-pr-handoff.c" if arg == "test-pr-transport.c" else arg
              for arg in TRANSPORT["FLAGS"])
EXPECTED_TRAY = """\
port=same rrq=before_release refused=1 queued=1 delivered=0 stale=1
port=same rrq=after_release refused=1 queued=1 delivered=1 stale=0
port=different rrq=before_release refused=1 queued=1 delivered=1 stale=0
port=different rrq=after_release refused=1 queued=1 delivered=1 stale=0
"""
# A candidate preserving the new request must deliver it in all four cases.
EXPECTED_DELIVERED = EXPECTED_TRAY.replace("delivered=0 stale=1", "delivered=1 stale=0")


class RadioHandoff(unittest.TestCase):
    def stage(self, work, sources=None):
        with patch.object(sys, "path", sys.path.copy()):
            if sources is None:
                sources = runpy.run_path(str(RADIO / "build_tray.py"))["tray_sources"]
            sources(work)
        with tempfile.TemporaryDirectory() as tmp:
            fixture = Path(tmp)
            panel = TRANSPORT["RadioPrTransport"]().stage(fixture)
            # The shared callback extraction is valid only for this driver.
            self.assertEqual((fixture / "alioth_ipcr.c").read_bytes(),
                             (work / "alioth_ipcr.c").read_bytes())
            for name in ("fixture.inc", "callbacks.inc", "test-pr-transport.c"):
                shutil.copyfile(fixture / name, work / name)
        shutil.copyfile(RADIO / "test-pr-handoff.c", work / "test-pr-handoff.c")
        return panel

    def replay(self, work, *, arm64=False, sources=None, expected=EXPECTED_TRAY):
        panel = self.stage(work, sources)
        if arm64:
            panel["pinned"](ROOT / "build/host-root/usr/bin/qemu-aarch64",
                            "05656008dd72be1c4bf700ffba54a3c6cdbcbde3b669cb16860f096ef3e5a381")
            panel["sandbox"](work, "--chdir", "/stage", "/usr/bin/aarch64-linux-gnu-gcc",
                             "-static", *FLAGS)
            panel["sandbox"](work, "--chdir", "/stage", "/usr/bin/bash", "-euc",
                             "qemu-aarch64 ./replay > result")
            result = (work / "result").read_text()
        else:
            subprocess.run(["cc", *FLAGS], cwd=work, check=True, timeout=30)
            result = subprocess.check_output([work / "replay"], cwd=work, text=True, timeout=10)
        self.assertEqual(result, expected)

    def test_host_tray_handoff(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.replay(Path(tmp))

    if os.environ.get("ALIOTH_X55_E2E") == "1":
        def test_arm64_tray_handoff(self):
            with tempfile.TemporaryDirectory(dir=ROOT / "build") as tmp:
                self.replay(Path(tmp), arm64=True)


if __name__ == "__main__":
    unittest.main()
