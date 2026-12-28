"""Apply the boot-only Sahara change to an isolated guard4 source copy."""
import hashlib
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
KERNEL = ROOT / "cellular/kernel"
START = ROOT / "cellular/start"
BASE = KERNEL / "alioth_sahara.c"
PATCH = START / "sahara.patch"
PASS = "PASS guard4, 17 images, READ_DATA64, DONE_RESP, boot_status\n"
FLAGS = ["-std=gnu11", "-O2", "-Wall", "-Wextra", "-Werror", "-Wno-unused-parameter"]


class StartupSahara(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        self.assertEqual(hashlib.sha256(BASE.read_bytes()).hexdigest(),
                         "01ceca4eb446999e8ee9234073e07cefb42a7909366413eac3c86b5163d2d2d4")
        src = self.work / BASE.name
        src.write_bytes(BASE.read_bytes())
        subprocess.run(["patch", "--silent", "--batch", "--forward", "--fuzz=0", "-p1"],
                       input=PATCH.read_bytes(), cwd=self.work, timeout=10, check=True)
        self.code = src.read_text()

    def test_firmware_names_and_scope(self):
        def paths(code):
            return re.findall(r'\[(\d+)]\s*= "(qcom/sdx55m/[^"]+)"', code)

        self.assertEqual(len(paths(self.code)), 17)
        self.assertEqual(paths(self.code), paths(BASE.read_text()))
        self.assertEqual(self.code.count("request_firmware_direct("), 1)
        for token in ("driver.groups = sahara_groups", "__ATTR(boot_status, 0400, boot_status_show, NULL)",
                      '"qcom-sdx55m-alioth"', "READ_DATA64 = 0x12", "EXPORT_SYMBOL_GPL(alioth_sahara_abort)"):
            self.assertIn(token, self.code)
        self.assertEqual(self.code.split("void alioth_sahara_abort(void)\n{", 1)[1].split("}", 1)[0].strip(),
                         "atomic_set(&boot_aborted, 1);")
        for token in ("kernel_write", "filp_open", "dev_coredump", "blkdev_get", "module_param", "EXECUTE"):
            self.assertNotIn(token, self.code)
        self.assertEqual(self.code.split("static bool valid_region", 1)[1].split("static int next_packet")[0],
                         BASE.read_text().split("static bool valid_region", 1)[1].split("static int next_packet")[0])

    def replay_sources(self):
        # Extend the host mocks with a controller, a firmware wait hook,
        # per-ID filename checks and ARM64's u64 printf type.
        legacy = (KERNEL / "test-vectors.c").read_text()
        legacy = legacy.replace("struct mhi_device { int dev; };",
                                "struct mhi_device { int dev; struct mhi_controller *mhi_cntrl; };")
        legacy = legacy.replace('!strcmp(name,"qcom/sdx55m/apps.mbn")', '!strcmp(name,expected_name)')
        legacy = legacy.replace("requests++;", "requests++; firmware_wait();")
        legacy = legacy.replace("typedef uint64_t u64;", "typedef unsigned long long u64;")
        (self.work / "legacy.inc").write_text(legacy)
        for name, start, end in (("protocol", "#define SAHARA_MTU", "static void complete_packet"),
                                 ("probe", "static void complete_packet", "static void sahara_remove")):
            (self.work / (name + ".inc")).write_text(self.code[self.code.index(start):self.code.index(end)])
        (self.work / "test-sahara.c").write_bytes((START / "test-sahara.c").read_bytes())

    def test_real_protocol_and_probe(self):
        self.replay_sources()
        subprocess.run(["cc", *FLAGS, "test-sahara.c", "-o", "replay"],
                       cwd=self.work, check=True, timeout=30)
        self.assertEqual(subprocess.check_output([self.work / "replay"], text=True, timeout=10), PASS)

    if os.environ.get("ALIOTH_X55_E2E") == "1":
        def test_arm64_protocol_and_probe(self):
            self.replay_sources()
            with patch.object(sys, "path", sys.path.copy()):
                panel = runpy.run_path(str(ROOT / "scripts/build-alioth-panel120.py"))
            panel["pinned"](ROOT / "build/host-root/usr/bin/qemu-aarch64",
                            "05656008dd72be1c4bf700ffba54a3c6cdbcbde3b669cb16860f096ef3e5a381")
            panel["sandbox"](self.work, "--chdir", "/stage", "/usr/bin/aarch64-linux-gnu-gcc",
                             "-static", *FLAGS, "test-sahara.c", "-o", "replay")
            panel["sandbox"](self.work, "--chdir", "/stage", "/usr/bin/bash", "-euc",
                             "qemu-aarch64 ./replay > result")
            self.assertEqual((self.work / "result").read_text(), PASS)


if __name__ == "__main__":
    unittest.main()
