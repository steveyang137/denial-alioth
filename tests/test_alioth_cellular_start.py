"""Cross-check the K40's cached trial record against the two startup bundles."""
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "cellular/start/build.py"
FW = ROOT / "cellular/firmware"
with patch.object(sys, "path", sys.path.copy()):
    START = runpy.run_path(str(BUILD))
    HOST = runpy.run_path(str(FW / "bundle.py"))
    REFERENCE = runpy.run_path(str(FW / "reference.py"))
OUTPUT = START["OUTPUT"]
RECORD = json.loads((ROOT / "tests/fixtures/k40-x55-start.json").read_text())
LIB = HOST["trial_library"]()
PHONE = {}
exec(compile(LIB, "trial", "exec"), PHONE)


class Startup(unittest.TestCase):
    def test_startup_controller_callbacks(self):
        # Keep the same callbacks as the deployed module. Mock the PCI device
        # and MHI calls so failures, including an interrupted start, stay local.
        code = (BUILD.parent / "controller.c").read_text()
        self.assertEqual(START["digest"](code.encode()),
                         "2dae73e3575d96bd4b155e956ea90551454d017f0bacfef19af10a4a149f7290")
        def section(begin, end):
            return code[code.index(begin):code.index(end)]
        with tempfile.TemporaryDirectory(dir=START["STACK"]["BUILD"]) as tmp:
            work = Path(tmp)
            START["plan"](work, START["STACK"]["KERNELS"][0])
            ext = work / "ext"
            fields = [s for s in (ext / "pci.inc").read_text().splitlines() if s.startswith("#define MHI_PM_")]
            self.assertEqual(len(fields), 2)
            (ext / "controller.inc").write_text("\n".join([
                *fields, section("enum trial_stage {", "static ssize_t boot_status_show"),
                section("static ssize_t x55_state_show", "static DEVICE_ATTR"),
                section("static void trial_status(", "static struct pci_driver alioth_x55_driver"),
            ]))
            (ext / "test-controller.c").write_bytes((BUILD.parent / "test-controller.c").read_bytes())
            flags = ["-std=gnu11", "-Wall", "-Wextra", "-Werror", "-Wno-unused-parameter",
                     "-O2", "test-controller.c", "-o", "replay"]
            expected = "PASS setup failures, single attempt, cached state, abort and shutdown order\n"
            subprocess.run(["cc", *flags], cwd=ext, timeout=20, check=True)
            self.assertEqual(subprocess.check_output([ext / "replay"], timeout=10, text=True), expected)
            if os.environ.get("ALIOTH_X55_E2E") == "1":
                panel = START["STACK"]["PANEL"]
                panel["pinned"](ROOT / "build/host-root/usr/bin/qemu-aarch64",
                                "05656008dd72be1c4bf700ffba54a3c6cdbcbde3b669cb16860f096ef3e5a381")
                panel["sandbox"](ext, "--chdir", "/stage", "/usr/bin/aarch64-linux-gnu-gcc",
                                 "-static", *flags)
                panel["sandbox"](ext, "--chdir", "/stage", "/usr/bin/bash", "-euc",
                                 "qemu-aarch64 ./replay > result")
                self.assertEqual((ext / "result").read_text(), expected)

    def test_module_pair_matches_ram_trial(self):
        manifest = json.loads((OUTPUT / "manifest.json").read_text())
        self.assertEqual(START["digest"](LIB.encode()), RECORD["trial_library_sha256"])
        self.assertEqual(RECORD["modules_sha256"], manifest["modules_sha256"])
        self.assertEqual(RECORD["modules_sha256"], PHONE["START_MODULES"])
        self.assertEqual({p.name for p in OUTPUT.iterdir()},
                         {"alioth_x55_pci.ko", "alioth_sahara.ko", "SHA256SUMS", "manifest.json"})
        modules = {name: (OUTPUT / name).read_bytes() for name in PHONE["START_MODULES"]}
        PHONE["verify_modules"](modules)
        self.assertEqual(START["digest"](START["BOOT"].read_bytes()), RECORD["ram_image_sha256"])
        self.assertEqual(manifest["boot_sha256"], RECORD["ram_image_sha256"])
        self.assertEqual(PHONE["BOOT_SUM"], RECORD["boot_b_before_and_after_sha256"])
        self.assertEqual(PHONE["OEM_SET"], RECORD["oem_set_sha256"])
        self.assertEqual(sorted(PHONE["X55"].values()), RECORD["oem_ids"])
        self.assertFalse(manifest["firmware_included"] or manifest["default_enabled"])
        self.assertEqual(manifest["network_channels"], [])
        self.assertEqual(manifest["channels"], {"SAHARA": [2, 3], "SAHARA_EFS": [10, 11]})

    def test_reference_public_file_set(self):
        inventory = REFERENCE["reference"]()
        compare = REFERENCE["compare"]
        self.assertEqual(compare(inventory, RECORD),
                         {"matching_public_files": 13, "total_bytes": 88645703,
                          "offline_only": True, "signature_checked_by_this_tool": False})
        for key, value in (("oem_bytes", 0), ("oem_ids", []), ("oem_set_sha256", "0" * 64)):
            with self.assertRaises(ValueError):
                compare(inventory, RECORD | {key: value})
        inventory["files"]["sbl1.mbn"]["size"] -= 1
        with self.assertRaises(ValueError):
            compare(inventory, RECORD)
        with patch.dict(REFERENCE["STOCK"], {"SHA": "0" * 64}):
            with self.assertRaises(ValueError):
                REFERENCE["reference"]()

    def test_two_source_trees_produce_published_profile(self):
        manifest = json.loads((OUTPUT / "manifest.json").read_text())
        for kernel in START["STACK"]["KERNELS"]:
            with tempfile.TemporaryDirectory() as tmp:
                work = Path(tmp)
                self.assertEqual(START["plan"](work, kernel), manifest["sources_sha256"])
                ext = work / "ext"
                profile = (ext / "profile.inc").read_text()
                self.assertIn('.fw = "qcom/sdx55m/sbl1.mbn"', profile)
                self.assertNotIn('"IPCR"', profile)
                self.assertNotIn('"IP_HW0"', profile)
                for token in ("mhi_sync_power_up", "pci_try_reset_function", "mod_timer"):
                    self.assertNotIn(token, (ext / "pci.inc").read_text())

    def test_trace_has_one_transfer_and_release(self):
        rows = RECORD["reports"]
        self.assertEqual(sorted(r["utc"] for r in rows), [r["utc"] for r in rows])
        self.assertLess(rows[0]["utc"], RECORD["ram_boot_utc"])
        self.assertLess(RECORD["ram_boot_utc"], rows[1]["utc"])
        self.assertEqual([r["phase"] for r in rows if r["phase"] != "transfer"],
                         ["before", "modules_in_ram", "gates", "sealed", "opt_in", "probe",
                          "mission", "clean", "return", "daily"])
        self.assertTrue(RECORD["sim_removed_by_owner"] and not RECORD["network_channels"])
        self.assertTrue(rows[0]["recovery"] and rows[0]["OEM_verified"])
        self.assertEqual((rows[3]["oem_count"], rows[3]["private_count"]), (13, 4))
        self.assertTrue(rows[-2]["path_restored"] and rows[-2]["ram_removed"])
        self.assertTrue(rows[-1]["recovery"] and rows[-1]["pcie2_disabled"] and rows[-1]["slot_b"])
        for row in rows:
            if "charge" in row:
                self.assertTrue(row["usb"] and row["charge"] >= 40 and row["temp_decic"] < 400)

    def test_first_independent_amss_confirmation(self):
        frames = [r for r in RECORD["reports"] if r["phase"] in ("transfer", "mission")]
        self.assertEqual(frames[0]["opened"], [21])
        self.assertEqual(frames[0]["cached"], "pbl")
        self.assertTrue(any(r["cached"] == "sbl" and r["events"] == ["sbl"] for r in frames))
        for prev, now in zip(frames, frames[1:]):
            self.assertLess(prev["ms"], now["ms"])
            for key in ("opened", "requested", "ended", "events"):
                self.assertLessEqual(set(prev[key]), set(now[key]))
            self.assertLessEqual(set(now["ended"]), set(now["requested"]))
            self.assertEqual((now["unknown"], now["error"]), (0, "none"))
        good = [r for r in frames if PHONE["ready_amss"](r, set(r["opened"]))]
        self.assertEqual([r["phase"] for r in good], ["transfer", "mission"])
        self.assertEqual(good[0]["ms"], 2537)
        self.assertGreaterEqual(good[-1]["stable_ms"], 2000)
        for row in good:
            self.assertEqual(row["events"], ["sbl", "amss"])
            self.assertEqual(row["ended"], [6, 8, 16, 17, 20, 23, 25, 29, 33, 34, 40, 41])
            self.assertEqual(set(row["opened"]), {21, *row["ended"]})
            self.assertEqual(set(RECORD["oem_ids"]) - set(row["opened"]), {36, 37, 38, 42})

    if os.environ.get("ALIOTH_X55_E2E") == "1":
        def test_startup_module_guests(self):
            subprocess.run([sys.executable, "-IB", BUILD, "--check"], cwd=ROOT,
                           check=True, timeout=420)

        def test_startup_firmware_guests(self):
            subprocess.run([sys.executable, "-IB", FW / "guest.py", "--startup"], cwd=ROOT,
                           check=True, timeout=420)


if __name__ == "__main__":
    unittest.main()
