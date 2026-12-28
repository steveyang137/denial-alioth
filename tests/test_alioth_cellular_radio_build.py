"""Offline checks for the isolated X55M control-channel modules."""
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "cellular/radio/build.py"
with patch.object(sys, "path", sys.path.copy()):
    RADIO = runpy.run_path(str(BUILD))
    from alioth_artifacts import digest, sums, tree
START = RADIO["START"]
STACK = RADIO["STACK"]
OUTPUT = RADIO["OUTPUT"]


class RadioBuild(unittest.TestCase):
    def test_serial_console_taint_interleaving_preserves_failures(self):
        check = RADIO["check_guest"]
        notice = "[    1.582742] alioth_sahara: loading out-of-tree module taints kernel.\n"
        lines = [
            "PASS selector 65536 combinations, 25 single changes",
            "PASS default gate N, no binding",
            "PASS enabled parameter still requires K40",
            "PASS status, no endpoints, unload",
            "[    1.617671] reboot: Power down",
        ]
        clean = "\n".join(lines) + "\n"
        check(0, clean)
        check(0, clean.replace(lines[0], lines[0] + "\n" + notice.rstrip()))
        mixed = clean.replace(lines[0], lines[0] + notice)
        check(0, mixed)
        with self.assertRaises(ValueError):
            check(1, mixed)
        for line in lines:
            with self.subTest(missing=line), self.assertRaises(ValueError):
                check(0, mixed.replace(line, ""))
        for extra in (lines[1], lines[-1], notice, "WARNING: CPU: 0", "FAIL query",
                      "BUG: task blocked", "Unknown symbol", "KASAN:", "Oops:", "Call trace:",
                      "Kernel panic", "unbalanced", "disagrees about version"):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                check(0, mixed + extra)
        with self.assertRaises(ValueError):
            check(0, mixed.replace("alioth_sahara:", "other:"))
        with self.assertRaises(ValueError):
            check(0, clean + "WARN" + notice + "ING: stopped")

    def test_guest_is_diskless_and_has_no_passthrough(self):
        args = START["VM"]["qemu_command"]("image", "ramdisk")
        self.assertEqual(args[args.index("-nic") + 1], "none")
        self.assertEqual(args[args.index("-accel") + 1], "tcg,thread=single")
        self.assertIn("-nodefaults", args)
        self.assertIn("-no-user-config", args)
        self.assertTrue({"-device", "-drive", "-usbdevice", "-netdev", "-blockdev"}.isdisjoint(args))

    def test_mismatched_builds_cannot_publish(self):
        build = Mock(side_effect=[{"alioth_ipcr.ko": b"one"}, {"alioth_ipcr.ko": b"two"}])
        publish = Mock()
        with patch.dict(RADIO["main"].__globals__, {"build": build}), \
                patch.dict(STACK, {"publish": publish}), patch.object(sys, "argv", [str(BUILD)]):
            with self.assertRaisesRegex(ValueError, "independent radio builds differ"):
                RADIO["main"]()
        self.assertEqual([args[0][0] for args in build.call_args_list], list(STACK["KERNELS"]))
        publish.assert_not_called()

    def test_previous_sources_and_boot_image(self):
        previous = json.loads((START["OUTPUT"] / "manifest.json").read_bytes())
        self.assertEqual(RADIO["START_SOURCES"], previous["sources_sha256"])
        self.assertEqual(RADIO["SAHARA_SHA"], previous["modules_sha256"]["alioth_sahara.ko"])
        self.assertEqual(RADIO["BOOT_SHA"], previous["boot_sha256"])
        self.assertEqual(digest(RADIO["BOOT"].read_bytes()), previous["boot_sha256"])
        # Refuse an unexpected change to any part of the one-attempt path.
        for key in previous["sources_sha256"]:
            variant = previous["sources_sha256"] | {key: "0" * 64}
            with self.subTest(changed=key), patch.dict(START, {"plan": lambda *a: variant}), \
                    self.assertRaisesRegex(ValueError, "startup profile"):
                RADIO["plan"](None, None)

    def test_only_add_an_isolated_channel_pair_and_one_event_ring(self):
        extra = [
            '\tMHI_CHANNEL_CONFIG_UL(20, "X55_IPCR", 64, 2),\n',
            '\tMHI_CHANNEL_CONFIG_DL(21, "X55_IPCR", 64, 2),\n',
            '\tMHI_EVENT_CONFIG_SW_DATA(2, 256),\n',
        ]
        manifest = json.loads((OUTPUT / "manifest.json").read_bytes())
        for kernel in STACK["KERNELS"]:
            with self.subTest(kernel=kernel.name), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                sources = RADIO["plan"](root, kernel)
                self.assertEqual(sources, manifest["sources_sha256"])
                self.assertEqual(set(sources), {*RADIO["START_SOURCES"], "Kbuild",
                                                 "alioth_ipcr.c", "ipcr-wire.h"})
                profile = (root / "ext/profile.inc").read_text()
                for line in extra:
                    self.assertEqual(profile.count(line), 1)
                    profile = profile.replace(line, "")
                self.assertEqual(digest(profile.encode()), RADIO["START_SOURCES"]["profile.inc"])
                for name, original in RADIO["START_SOURCES"].items():
                    if name != "profile.inc":
                        self.assertEqual(sources[name], original)
                for name in ("alioth_ipcr.c", "ipcr-wire.h"):
                    self.assertEqual(sources[name], digest((BUILD.parent / name).read_bytes()))

    def test_exact_control_only_bundle(self):
        files = tree(OUTPUT)
        self.assertEqual(files.pop("SHA256SUMS"), sums(files))
        manifest = json.loads(files.pop("manifest.json"))
        self.assertEqual(set(files), {"alioth_sahara.ko", "alioth_x55_pci.ko", "alioth_ipcr.ko"})
        self.assertEqual({n: digest(data) for n, data in files.items()}, manifest["modules_sha256"])
        self.assertEqual(files["alioth_sahara.ko"], (START["OUTPUT"] / "alioth_sahara.ko").read_bytes())
        self.assertNotEqual(files["alioth_x55_pci.ko"], (START["OUTPUT"] / "alioth_x55_pci.ko").read_bytes())
        self.assertEqual(manifest["format"], "alioth-x55-radio-v1")
        self.assertEqual(manifest["boot_sha256"], RADIO["BOOT_SHA"])
        self.assertEqual(manifest["channels"], {"SAHARA": [2, 3], "SAHARA_EFS": [10, 11],
                                                "X55_IPCR": [20, 21]})
        self.assertEqual(manifest["network_channels"], [])
        for field in ("default_enabled", "firmware_included", "system_qrtr"):
            self.assertIs(manifest[field], False)
        self.assertEqual(set(manifest["guests_sha256"]), {"daily", "rebuilt"})
        self.assertEqual(len(set(manifest["guests_sha256"].values())), 2)

    def test_no_automatic_alias_or_system_router_dependency(self):
        info = STACK["modinfo"]
        stock = STACK["STOCK"] / "net/qrtr/qrtr-mhi.ko.zst"
        client = OUTPUT / "alioth_ipcr.ko"
        self.assertEqual(info(stock, "alias"), "mhi:IPCR")
        self.assertEqual(info(client, "alias"), "")
        self.assertEqual(info(client, "parmtype"), "")
        self.assertEqual(info(client, "depends"), "mhi")
        for path in (client, OUTPUT / "alioth_x55_pci.ko"):
            sections = STACK["PANEL"]["elf_sections"](path.read_bytes())
            strings = sections[".rodata"].split(b"\0")
            self.assertIn(b"X55_IPCR", strings)
            for label in (b"IPCR", b"IP_HW0", b"DIAG"):
                self.assertNotIn(label, strings)
            imports = subprocess.check_output(["nm", "-u", path], text=True, timeout=10)
            self.assertNotRegex(imports, r"\b(qrtr_|rmnet_|register_netdev|pci_try_reset_function)")

    if os.environ.get("ALIOTH_X55_E2E") == "1":
        def test_rebuild_and_replay_both_mhi_cores(self):
            run = subprocess.run([sys.executable, "-IBu", BUILD, "--check"], cwd=ROOT,
                                 stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                 stderr=subprocess.STDOUT, text=True, timeout=420)
            self.assertEqual(run.returncode, 0, run.stdout[-3000:])
            passed = [s for s in run.stdout.splitlines() if s.startswith("PASS ")]
            self.assertEqual(passed, [
                f"PASS {kernel.name} {core} default and enabled parameters, status, no endpoints"
                for kernel in STACK["KERNELS"] for core in ("mhi.ko.zst", "mhi.ko")
            ] + ["PASS two identical builds and four ARM64 guests with isolated IPCR"])


if __name__ == "__main__":
    unittest.main()
