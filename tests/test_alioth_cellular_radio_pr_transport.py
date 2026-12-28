"""Exercise the candidate's IPCR transport and callbacks with an in-memory MHI peer."""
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
         "-O2", "test-pr-transport.c", "-o", "replay")
EXPECTED = """\
PASS hello, service 4096 instance 3 version 1 and bounded advertisements
PASS root-only sysfs, one-shot queue reads and QRTR acknowledgements
PASS independent peers, delayed ACKs, released tokens and port replacement
PASS write refusal, invalid opcodes and no caller-supplied destination
PASS fragmented 8196-byte datagram, lost and reordered fragments
PASS per-peer backpressure, resume identity, retries and transmit completion
PASS peer, queue, port, packet and byte budgets
PASS invalid input, unavailable memory, device withdrawal and reset
"""


class RadioPrTransport(unittest.TestCase):
    def stage(self, work):
        with patch.object(sys, "path", sys.path.copy()):
            build = runpy.run_path(str(RADIO / "build_pr.py"))
        build["pr_sources"](work)
        # Share the prior mock's byte operations, device, lock and sysfs
        # primitives. This peer needs several outstanding DMA buffers.
        mock = (RADIO / "test-ipcr.c").read_text()
        fixture = mock[:mock.index("enum { MODEM =")]
        fixture += mock[mock.index("struct device {"):mock.index("static u8 *uplink, *downlink;")]
        fixture += mock[mock.index("static void radio_remove("):mock.index('#include "callbacks.inc"')]
        (work / "fixture.inc").write_text(fixture)
        src = (work / "alioth_ipcr.c").read_text()
        self.assertIn("__ATTR(configuration, 0600, configuration_show, configuration_store)", src)
        self.assertEqual(src.count("&driver_attr_configuration.attr,"), 1)
        callbacks = src[src.index("#define RADIO_RX"):src.index("static struct driver_attribute")]
        callbacks += src[src.index("static int radio_probe("):
                         src.index("static const struct mhi_device_id radio_channels")]
        self.assertIn('#include "pr-transport.h"', callbacks)
        self.assertEqual((work / "pr-transport.h").read_bytes(), (RADIO / "pr-transport.h").read_bytes())
        (work / "callbacks.inc").write_text(callbacks)
        shutil.copyfile(RADIO / "test-pr-transport.c", work / "test-pr-transport.c")
        return build["STACK"]["PANEL"]

    def test_host_synthetic_mhi_transport(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            self.stage(work)
            subprocess.run(["cc", *FLAGS], cwd=work, check=True, timeout=30)
            self.assertEqual(subprocess.check_output([work / "replay"], cwd=work,
                                                     text=True, timeout=10), EXPECTED)

    if os.environ.get("ALIOTH_X55_E2E") == "1":
        def test_arm64_synthetic_mhi_transport(self):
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
