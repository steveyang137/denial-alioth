"""Offline checks of the manual K40 X55M trial, without connecting to any phone."""
from dataclasses import replace
import json
import os
from pathlib import Path
import runpy
import struct
import subprocess
import sys
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
HERE = ROOT / "cellular/boot"
with mock.patch.object(sys, "path", sys.path.copy()):
    BOOT = runpy.run_path(str(HERE / "package.py"))
    CHECKS = runpy.run_path(str(HERE / "checks.py"))
    from alioth_artifacts import digest, sums, tree
    from alioth_boot import PAGE, align, properties, split_kernel

PROBE = BOOT["PROBE"]
OUT = BOOT["OUTPUT"]
NAME = BOOT["IMAGE"]
PORT = "/soc@0/pcie@1c10000/pcie@0"
ENDPOINT = PORT + "/wwan@0"
ARGS = (b"module_blacklist=mhi_pci_generic modprobe.blacklist=mhi_pci_generic "
        b"systemd.mask=ModemManager.service systemd.mask=dbus-org.freedesktop.ModemManager1.service "
        b"firmware_class.path=/run/alioth-x55")


class TrialBoot(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = PROBE["panel_base"]()
        cls.image = (OUT / NAME).read_bytes()
        cls.manifest = json.loads((OUT / "manifest.json").read_text())
        cls.size, = struct.unpack_from("<I", cls.image, 8)
        cls.kernel, cls.dtb = split_kernel(cls.image[PAGE:PAGE + cls.size])

    def test_trial_reuses_observed_kernel_and_daily_ramdisk(self):
        kernel, discovery, inputs, outputs = PROBE["pair"]()
        observed = PROBE["OUTPUT"] / PROBE["IMAGE"]
        PROBE["verify_image"](observed.read_bytes(), self.base, kernel, discovery)
        self.assertEqual(digest(observed.read_bytes()), BOOT["PROBE_SHA"])
        self.assertEqual(digest(outputs), BOOT["PROBE_LOCK"])
        self.assertEqual(kernel, self.kernel)
        extra = [observed, PROBE["PANEL"], HERE / "trial.dtsi"]
        self.assertEqual((OUT / "inputs.sha256").read_bytes(), inputs + sums({
            str(path.relative_to(ROOT)): path.read_bytes() for path in extra}))
        self.assertEqual((OUT / "output.sha256").read_bytes(), outputs.replace(
            sums({PROBE["DT"]: discovery}), sums({PROBE["DT"]: self.dtb})))
        self.assertEqual(self.image, BOOT["pack"](self.base, kernel, self.dtb))
        start = PAGE + align(self.size)
        self.assertEqual(self.image[start:], self.base.ramdisk.ljust(align(len(self.base.ramdisk)), b"\0"))
        self.assertEqual(self.image[64:576].rstrip(b"\0"), self.base.header[64:576].rstrip(b"\0") + b" " + ARGS)
        self.assertEqual(self.manifest["extra_arguments"], ARGS.decode())
        self.assertEqual(len(self.image), 30081024)

    def test_bundle_inventory_and_no_new_early_payload(self):
        files = tree(OUT)
        self.assertEqual(files.pop("SHA256SUMS"), sums(files))
        self.assertEqual(set(files), {NAME, "inputs.sha256", "output.sha256", "manifest.json"})
        for field, blob in (("sha256", self.image), ("dtb_sha256", self.dtb), ("kernel_sha256", self.kernel),
                            ("initramfs_sha256", self.base.ramdisk)):
            self.assertEqual(self.manifest[field], digest(blob))
        self.assertEqual(self.manifest["initramfs_sha256"], PROBE["RAMDISK_SHA"])
        self.assertEqual(self.manifest["matching_builds"], 2)
        self.assertEqual(self.manifest["new_dtc_warnings"], 0)
        self.assertEqual(self.manifest["inherited_dtc_warnings"], 32)
        for key in ("firmware_included", "modem_modules_included", "phone_tested"):
            self.assertIs(self.manifest[key], False)

    def test_endpoint_available_and_every_unrelated_property_unchanged(self):
        old = properties(PROBE["GUARD_DTB"].read_bytes())
        new = properties(self.dtb)
        self.assertEqual(new.keys(), old.keys())
        delta = {(node, name): (props.get(name), new[node].get(name))
                 for node, props in old.items() for name in props.keys() | new[node].keys()
                 if props.get(name) != new[node].get(name)}
        self.assertEqual(delta, {("/chosen", "denial,x55-boot"): (None, b"v1\0"),
                                 (PORT, "aspm-no-l0s"): (None, b"")})
        self.assertEqual(new["/aliases"]["alioth-modem"], ENDPOINT.encode() + b"\0")
        self.assertEqual(new[ENDPOINT]["reg"], struct.pack(">5I", 0x10000, 0, 0, 0, 0))
        self.assertEqual(new[ENDPOINT]["compatible"], b"pci17cb,0306\0")
        self.assertEqual(new[ENDPOINT]["qcom,flashless"], b"")
        self.assertNotIn("status", new[ENDPOINT])
        self.assertEqual([path for path, props in new.items() if "aspm-no-l0s" in props], [PORT])
        self.assertEqual(self.manifest["board_marker"], "/chosen/denial,x55-boot")
        self.assertEqual(self.manifest["marker_value"], "v1")

    def test_reject_probe_daily_guard_and_damaged_dtbs(self):
        for blob in (self.base.dtb, PROBE["GUARD_DTB"].read_bytes(),
                     (BOOT["BUILD"] / "alioth-kernel-x55-v1-b/obj" / PROBE["DT"]).read_bytes()):
            with self.assertRaisesRegex(ValueError, "unexpected change"):
                BOOT["validate_dt"](blob)
        for token in (b"denial,x55-boot\0", b"aspm-no-l0s\0", b"qcom,flashless\0", b"pci17cb,1101\0"):
            self.assertEqual(self.dtb.count(token), 1)
            with self.subTest(token=token), self.assertRaisesRegex(ValueError, "unexpected change"):
                BOOT["validate_dt"](self.dtb.replace(token, b"x" + token[1:]))

    def test_reject_changed_boot_header_sections_arguments_and_padding(self):
        altered = bytearray(self.image)
        offsets = [0, 8, 16, 576, 608, PAGE, PAGE + len(self.kernel), PAGE + self.size,
                   PAGE + align(self.size), len(altered) - 1]
        offsets.extend(self.image.index(key) for key in ARGS.split())
        for offset in offsets:
            with self.subTest(offset=offset), self.assertRaises(ValueError):
                altered[offset] ^= 1
                BOOT["verify_image"](altered, self.base, self.kernel, self.dtb)
            altered[offset] ^= 1
        for image in (self.image[:-1], self.image + b"\0"):
            with self.assertRaises(ValueError):
                BOOT["verify_image"](image, self.base, self.kernel, self.dtb)
        with self.assertRaisesRegex(ValueError, "kernel or appended DTB"):
            BOOT["verify_image"](self.image, self.base, self.base.kernel, self.dtb)

    def test_reject_preexisting_overrides_or_truncation(self):
        for extra in (b"module_blacklist=other", b"systemd.mask=test", b"alioth_x55_pci.alioth_sdx55m=1",
                      b"firmware_class.path=/wrong", b"x" * 500, b"a\0b"):
            header = self.base.header[:64] + extra.ljust(512, b"\0") + self.base.header[576:]
            with self.subTest(extra=extra[:32]), self.assertRaises(ValueError):
                BOOT["command_line"](replace(self.base, header=header))

    def test_kernel_and_userspace_controls_are_preserved(self):
        first, second = self.manifest["virtual_xhci"]
        for trial, row in ((False, first), (True, second)):
            self.assertEqual(row, {"trial": trial, "driver": "xhci", "generic_blocked": trial,
                                   "sahara_loadable": True, "daily_modules": 22,
                                   "custom_firmware_path_observed": trial})
        userspace = self.manifest["arm64_userspace"]
        self.assertEqual(userspace["masked"], ["ModemManager.service",
                                              "dbus-org.freedesktop.ModemManager1.service"])
        self.assertEqual(userspace["x55_early"], [])
        self.assertEqual(userspace["x55_rootfs"], [])
        self.assertIn("mhi", userspace["wlan"])
        self.assertEqual(userspace["wlan"][-1], "ath11k_pci")

    def test_missing_or_ambiguous_virtual_evidence_fails(self):
        check = CHECKS["check_log"]
        log = """PASS virtual PCI slot visible, driver=xhci
PASS module /mhi.ko.zst mhi
PASS module /alioth_sahara.ko alioth_sahara
PASS stock and guard4 blocked, Sahara loadable
PASS cfg80211 opened database and signature under /lib/firmware
PASS cfg80211 opened database and signature under /run/alioth-x55
PASS VM boot 7.2.0 aarch64
reboot: Power down"""
        daily = {"mhi.ko.zst"}
        check(log, True, daily)
        for item in log.splitlines():
            with self.subTest(missing=item), self.assertRaises(ValueError):
                check(log.replace(item, ""), True, daily)
        for extra in ("PASS module /mhi_pci_generic.ko.zst mhi_pci_generic",
                      "PASS module /candidate.ko mhi_pci_generic", "PASS VM boot 7.2.0 aarch64",
                      "FAIL VM", "Unknown symbol", "WARNING: CPU:", "failed to load regulatory.db"):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                check(log + "\n" + extra, True, daily)
        with self.assertRaises(ValueError):
            check(log, False, daily)


if os.environ.get("ALIOTH_X55_E2E") == "1":
    class IsolatedTrial(unittest.TestCase):
        def test_rebuild_and_compare_private_guests(self):
            run = subprocess.run([sys.executable, "-IBu", HERE / "package.py", "--check"],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                 stderr=subprocess.STDOUT, text=True, timeout=300)
            self.assertEqual(run.returncode, 0, run.stdout[-3500:])
            self.assertEqual(json.loads(run.stdout), json.loads((OUT / "manifest.json").read_text()))


if __name__ == "__main__":
    unittest.main()
