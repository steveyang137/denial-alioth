"""Offline checks for the standalone, opt-in K40 X55M PCI controller."""
import json
import os
from pathlib import Path
import runpy
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
HERE = ROOT / "cellular/x55"
with mock.patch.object(sys, "path", sys.path.copy()):
    STACK = runpy.run_path(str(HERE / "build.py"))
    from alioth_artifacts import digest, sums, tree
    from alioth_boot import properties
KERNELS = STACK["KERNELS"]
OUT = STACK["OUTPUT"]
ALIAS = "pci:v000017CBd00000306sv000017CBsd0000010Cbc*sc*i*"
RESULT = "PASS selector 65536 combinations, 25 single changes"


class StandaloneController(unittest.TestCase):
    def test_real_selector_against_synthetic_nodes(self):
        with tempfile.TemporaryDirectory(dir=STACK["BUILD"], prefix="alioth-x55-stack-test-") as tmp:
            binary = Path(tmp) / "selector"
            subprocess.run(["cc", "-std=gnu11", "-DSTANDALONE", "-O2", "-Wall", "-Wextra",
                            "-Werror", HERE / "test-selector.c", "-o", binary], check=True, timeout=30)
            self.assertEqual(subprocess.check_output([binary], text=True, timeout=5), RESULT + "\n")

    def test_guard4_profile_and_lifecycle_in_both_builds(self):
        copies = []
        for kernel in KERNELS:
            with tempfile.TemporaryDirectory(dir=STACK["BUILD"], prefix="alioth-x55-stack-test-") as tmp:
                work = Path(tmp)
                STACK["sources"](work, kernel)
                self.assertEqual(digest((work / STACK["PCI"]).read_bytes()), STACK["LIFE"]["FIXED"])
                copies.append(tree(work / "ext"))
        self.assertEqual(*copies)
        files = copies[0]
        self.assertEqual(files["alioth_sahara.c"], (HERE.parent / "kernel/alioth_sahara.c").read_bytes())
        self.assertEqual(files["mhi_net.c"], (KERNELS[0] / "src/drivers/net/mhi_net.c").read_bytes())
        self.assertEqual(files["profile.inc"].count(b"static const struct mhi_pci_dev_info "), 1)
        self.assertIn(b".no_runtime_pm = true", files["profile.inc"])
        for channel in (b"SAHARA", b"SAHARA_EFS", b"IPCR", b"IP_HW0"):
            self.assertEqual(files["profile.inc"].count(b'"' + channel + b'"'), 2)
        host = files["host.inc"].decode()
        for forbidden in ("mhi_pci_generic", "id->driver_data", "edl_trigger", "edl_image"):
            self.assertNotIn(forbidden, host)
        probe = host.split("static int mhi_pci_probe(", 1)[1]
        self.assertLess(probe.index("mhi_pci_get_dev_info(pdev, id)"), probe.index("if (!info)"))
        self.assertLess(probe.index("if (!info)\n\t\treturn -ENODEV;"), probe.index("devm_kzalloc("))
        remove = host.split("static void mhi_pci_remove(", 1)[1].split("static void mhi_pci_shutdown(", 1)[0]
        self.assertLess(remove.index("timer_shutdown_sync("), remove.index("cancel_work_sync("))
        suspend = host.split("mhi_pci_runtime_suspend(", 1)[1].split("mhi_pci_runtime_resume(", 1)[0]
        self.assertEqual([line.strip().split("(")[0] for line in suspend.splitlines()
                          if line.strip().startswith(("timer_", "cancel_work"))],
                         ["timer_delete_sync", "cancel_work_sync", "timer_delete_sync"])

    def test_pinned_probe_tree_stays_ineligible(self):
        record = json.loads((ROOT / "tests/fixtures/k40-x55-probe.json").read_text())
        observed = [item["link"] for item in record["observations"] if item["phase"] in ("trial", "repeat")]
        self.assertEqual(len(observed), 2)
        for flags in observed:
            self.assertTrue(flags["x55"] and flags["subsystem_17cb_010c"] and flags["of_node_matches"])
            self.assertFalse(flags["driver_bound"])
        port = "/soc@0/pcie@1c10000/pcie@0"
        ep = port + "/wwan@0"
        for kernel in KERNELS:
            obj = kernel / "obj"
            self.assertEqual(digest((kernel / "pcie/output.sha256").read_bytes()), STACK["PROBE_LOCK"])
            for name, expected in STACK["PINS"].items():
                self.assertEqual(digest((obj / name).read_bytes()), expected)
            dt = properties((obj / "arch/arm64/boot/dts/qcom/sm8250-xiaomi-alioth.dtb").read_bytes())
            self.assertEqual(dt["/aliases"]["alioth-modem"], ep.encode() + b"\0")
            self.assertEqual(dt[port]["aspm-no-l0s"], b"")
            self.assertEqual(dt[ep]["compatible"], b"pci17cb,0306\0")
            self.assertEqual(dt[ep]["reg"], struct.pack(">5I", 0x10000, 0, 0, 0, 0))
            self.assertEqual(dt[ep]["status"], b"disabled\0")
            self.assertNotIn("qcom,flashless", dt[ep])

    def test_diskless_replay_rejects_missing_or_duplicate_evidence(self):
        command = STACK["LIFE"]["VM"]["qemu_command"]("image", "ramdisk")
        self.assertIn("-nodefaults", command)
        self.assertEqual(command[command.index("-nic") + 1], "none")
        self.assertEqual(command[command.index("-accel") + 1], "tcg,thread=single")
        self.assertTrue({"-drive", "-device", "-netdev", "-blockdev"}.isdisjoint(command))
        log = f"""{RESULT}
PASS stock dependencies
PASS PCI and MHI drivers registered, gate N 0400, QRTR socket, no endpoints
PASS seven modules unloaded
reboot: Power down"""
        check = STACK["check_log"]
        check(log, "stock")
        check(log.replace("stock", "rebuilt"), "rebuilt")
        probe = "PASS PCI match, neighboring subsystem rejected, probe returned -ENODEV"
        matched = log.replace("PASS stock dependencies", "PASS stock dependencies\n" + probe)
        check(matched, "stock", match=True)
        for bad in (log, matched.replace("-ENODEV", "0"), matched.replace(probe, probe + "\n" + probe)):
            with self.assertRaises(ValueError):
                check(bad, "stock", match=True)
        with self.assertRaises(ValueError):
            check(matched, "stock")
        for bad in (log.replace("stock", "rebuilt"), log.replace("N 0400", "Y 0400"),
                    log.replace("N 0400", "N 0600"), log.replace(RESULT, ""),
                    log.replace("PASS seven modules unloaded", ""), log.replace("reboot: Power down", ""),
                    log + "\n" + RESULT, log + "WARNING:", log + "Unknown symbol", log + "FAIL"):
            with self.assertRaises(ValueError):
                check(bad, "stock")

    def test_module_bundle_and_dependency_provenance(self):
        files = tree(OUT)
        self.assertEqual(files.pop("SHA256SUMS"), sums(files))
        manifest = json.loads(files.pop("manifest.json"))
        self.assertEqual(set(files), {"alioth_x55_pci.ko", "alioth_sahara.ko", "mhi_net.ko", "rmnet.ko"})
        self.assertEqual(manifest["modules_sha256"], {name: digest(data) for name, data in files.items()})
        self.assertEqual(manifest["source_lock_sha256"], digest(STACK["SOURCE"].read_bytes()))
        for name in ("selector.h", "controller.c"):
            self.assertEqual(manifest["controller_source_sha256"][name], digest((HERE / name).read_bytes()))
        self.assertEqual(manifest["rebuilt_dependencies_sha256"], STACK["CORE_SHAS"])
        stock = STACK["dependencies"](KERNELS[0] / "obj", True)
        self.assertEqual(manifest["stock_dependencies_sha256"], {name: digest(data) for name, data in stock.items()})
        guests = manifest["empty_arm64_guest_sha256"]
        self.assertEqual(set(guests), {"stock", "rebuilt"})
        self.assertNotEqual(guests["stock"], guests["rebuilt"])
        self.assertFalse(manifest["firmware_included"])
        self.assertFalse(manifest["modules_tested_on_device"])
        self.assertEqual(manifest["pci"]["alias"], ALIAS)
        self.assertEqual(manifest["pci"]["driver"], "alioth-x55-pci")
        self.assertEqual(manifest["pci"]["alioth_sdx55m_default"], "N")
        self.assertEqual(manifest["pci"]["permission"], "0400")
        modinfo = STACK["modinfo"]
        for name, data in files.items():
            self.assertEqual(struct.unpack_from("<H", data, 18)[0], 183)  # EM_AARCH64
            self.assertEqual(modinfo(OUT / name, "vermagic"), "7.2.0 SMP preempt mod_unload aarch64")
            self.assertEqual(modinfo(OUT / name, "depends"), "" if name == "rmnet.ko" else "mhi")
        self.assertEqual(modinfo(OUT / "alioth_x55_pci.ko", "alias"), ALIAS)
        self.assertEqual(modinfo(OUT / "alioth_x55_pci.ko", "parmtype"), "alioth_sdx55m:bool")
        self.assertNotIn(b"mhi-pci-generic", files["alioth_x55_pci.ko"])


if os.environ.get("ALIOTH_X55_E2E") == "1":
    class IsolatedReplay(unittest.TestCase):
        def replay(self, script, *args):
            result = subprocess.run([sys.executable, "-IBu", HERE.parent / script, *args],
                                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, text=True, timeout=900)
            self.assertEqual(result.returncode, 0, result.stdout[-3000:])
            return result.stdout

        def test_virtual_slot_and_module_policy(self):
            output = self.replay("pcie/package.py", "--check")
            self.assertIn('"virtual_xhci"', output)
            self.assertEqual(output.count('"daily_modules": 22'), 3)

        def test_reproducible_stack_against_both_dependency_sets(self):
            output = self.replay("x55/build.py", "--check")
            self.assertIn("PASS two identical offline builds and four empty ARM64 guests", output)
            probe = self.replay("x55/match.py")
            self.assertEqual(probe.count("PASS PCI match, neighboring subsystem rejected, probe returned -ENODEV"), 2)
            self.assertIn("PASS both kernels, identical guest archives, original controller", probe)

        def test_arm64_module_aliases(self):
            output = self.replay("x55/modalias.py")
            self.assertIn("PASS early index resolves panel only, shipped rootfs resolves generic X55", output)
            self.assertIn("PASS stock generic, both generic first, exact dedicated only", output)
            self.assertIn("PASS different subsystem still generic, Wi-Fi dependency plan unchanged", output)

if __name__ == "__main__":
    unittest.main()
