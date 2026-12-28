"""Offline K40 PCIe2 boot-image checks and replay of sanitized discovery flags."""
import json
from pathlib import Path
import runpy
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
HERE = ROOT / "cellular/pcie"
with mock.patch.object(sys, "path", sys.path.copy()):
    PKG = runpy.run_path(str(HERE / "package.py"))
READ = runpy.run_path(str(ROOT / "scripts/read-alioth-x55-link.py"))
RECORD = json.loads((ROOT / "tests/fixtures/k40-x55-probe.json").read_text())
POWER = ROOT / "build/alioth-kernel-power4-a"
PROBES = [ROOT / f"build/alioth-kernel-x55-v1-{label}" for label in "ab"]
ASPM = Path("drivers/pci/pcie/aspm.c")
DTS = Path(PKG["DT"]).with_suffix(".dts")
OUT = PKG["OUTPUT"]
RC = "/soc@0/pcie@1c10000"
PORT = RC + "/pcie@0"
EP = PORT + "/wwan@0"
PHY = "/soc@0/phy@1c16000"
WLAN = "/soc@0/pcie@1c00000"
UART = "/soc@0/geniqup@9c0000/serial@998000"
BLOCK = b"mhi_pci_generic,alioth_sahara"


@unittest.skipUnless((POWER / "src" / ASPM).is_file(), "requires cached power4 source")
class LinkPolicy(unittest.TestCase):
    def test_actual_aspm_functions_before_and_after(self):
        code = (POWER / "src" / ASPM).read_bytes()
        self.assertEqual(PKG["sha"](code),
                         "35868f5c2b5773d9409ecfe4cd8b3a8f7ff26196b91e1feb2fcb27b8b97a3b15")
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            for name in (ASPM, DTS):
                (work / name).parent.mkdir(parents=True)
                (work / name).write_bytes((POWER / "src" / name).read_bytes())
            for patched in (0, 1):
                if patched:
                    board = (ROOT / "kernel/optional/alioth-cellular.patch").read_bytes()
                    for patch in (board.split(b"diff --git a/drivers/", 1)[0],
                                  (HERE / "link.patch").read_bytes(), (HERE / "enumerate.patch").read_bytes()):
                        subprocess.run(["patch", "-s", "-p1", "--batch", "--forward", "--fuzz=0"],
                                       input=patch, cwd=work, check=True)
                    for probe in PROBES:
                        if (probe / "src").is_dir():
                            for name in (ASPM, DTS):
                                self.assertEqual((work / name).read_bytes(), (probe / "src" / name).read_bytes())
                source = (work / ASPM).read_text()
                start = source.index("static void pcie_aspm_override_default_link_state(")
                end = source.index("/* Configure the ASPM L1 substates.", start)
                (work / "policy.inc").write_text(source[start:end])
                subprocess.run(["cc", "-std=gnu11", "-O2", "-Wall", "-Wextra", "-Werror",
                                f"-DPATCHED={patched}", "-I", work, HERE / "test-aspm.c", "-o", work / "test"],
                               check=True, timeout=30)
                self.assertEqual(subprocess.check_output([work / "test"], text=True, timeout=10),
                                 f"ASPM 512 cases patched={patched}\n")


@unittest.skipUnless((OUT / PKG["IMAGE"]).is_file(), "requires the paired X55 probe builds")
class ProbeImage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = PKG["panel_base"]()
        cls.kernel, cls.dtb, cls.inputs, cls.outputs = PKG["pair"]()
        cls.data = (OUT / PKG["IMAGE"]).read_bytes()

    def test_independent_builds_and_boot_readback(self):
        self.assertEqual(self.inputs, (OUT / "inputs.sha256").read_bytes())
        self.assertEqual(self.outputs, (OUT / "output.sha256").read_bytes())
        self.assertEqual(len(self.outputs.splitlines()), 9)
        self.assertEqual(PKG["sha"](PKG["PANEL"].read_bytes()), RECORD["boot_b_before_sha256"])
        self.assertEqual(PKG["sha"](self.data), RECORD["ram_image_sha256"])
        self.assertEqual(PKG["pack"](self.base, self.kernel, self.dtb), self.data)
        self.assertEqual(self.data[64:576].rstrip(b"\0"), self.base.header[64:576].rstrip(b"\0")
                         + b" module_blacklist=" + BLOCK + b" modprobe.blacklist=" + BLOCK)
        size, _, ramdisk_size = struct.unpack_from("<III", self.data, 8)
        offset = 4096 + PKG["align"](size)
        self.assertEqual(self.data[offset:offset + ramdisk_size], self.base.ramdisk)
        self.assertEqual(len(self.data), 30081024)
        for build in PROBES:
            for name in ("drivers/bus/mhi/host/pci_generic.c", "drivers/pci/bus.c", "drivers/pci/of.c"):
                self.assertEqual((build / "src" / name).read_bytes(), (POWER / "src" / name).read_bytes())
            self.assertEqual((build / "obj/.config").read_bytes(), (POWER / "obj/.config").read_bytes())
        manifest = json.loads((OUT / "manifest.json").read_text())
        self.assertFalse(manifest["firmware_included"])
        self.assertEqual([(row["driver"], row["mhi_modules"], row["daily_modules"])
                          for row in manifest["virtual_xhci"]],
                         [("xhci", "loadable", 22), ("none", "loadable", 22), ("none", "blocked", 22)])

    def test_reject_changed_sections_and_arguments(self):
        altered = bytearray(self.data)
        for offset in (0, 8, 16, self.data.index(b"module_blacklist="), self.data.index(b"modprobe.blacklist="),
                       576, 608, 4096, 4096 + len(self.kernel), len(self.data) - 4096, len(self.data) - 1):
            with self.subTest(offset=offset), self.assertRaises(ValueError):
                altered[offset] ^= 1
                PKG["verify_image"](altered, self.base, self.kernel, self.dtb)
            altered[offset] ^= 1
        with self.assertRaisesRegex(ValueError, "kernel or appended DTB"):
            PKG["verify_image"](self.data, self.base, self.base.kernel, self.dtb)

    def test_exact_guard4_delta_and_unmodified_wireless(self):
        props = PKG["properties"]
        wired, candidate, daily = map(props, (PKG["GUARD_DTB"].read_bytes(), self.dtb, self.base.dtb))
        self.assertEqual(wired.keys(), candidate.keys())
        diff = {(node, name): (old.get(name), candidate[node].get(name))
                for node, old in wired.items() for name in old.keys() | candidate[node].keys()
                if old.get(name) != candidate[node].get(name)}
        self.assertEqual(diff, {(EP, "qcom,flashless"): (b"", None),
                                (EP, "status"): (None, b"disabled\0"), (PORT, "aspm-no-l0s"): (None, b"")})
        self.assertEqual(candidate[RC]["status"], b"okay\0")
        self.assertEqual(candidate[PHY]["status"], b"okay\0")
        self.assertEqual(candidate[RC]["linux,pci-domain"], struct.pack(">I", 2))
        self.assertEqual(candidate[EP]["reg"], struct.pack(">5I", 0x10000, 0, 0, 0, 0))
        self.assertEqual(candidate["/aliases"]["alioth-modem"], EP.encode() + b"\0")
        self.assertEqual(candidate[WLAN + "/pcie@0/wifi@0"]["compatible"], b"pci17cb,1101\0")
        self.assertEqual(candidate[UART + "/bluetooth"]["compatible"], b"qcom,qca6390-bt\0")
        self.assertEqual([k for k, v in candidate.items() if "aspm-no-l0s" in v], [PORT])

        def radio_nodes(tree):
            # DTC renumbers two local phandles when the additional pins are referenced.
            return {node: {k: v for k, v in props.items() if k != "phandle"}
                    for node, props in tree.items() if node.startswith((WLAN, UART, "/soc@0/phy@1c06000"))}

        self.assertEqual(radio_nodes(candidate), radio_nodes(daily))
        for token in (b"aspm-no-l0s\0", b"pci17cb,0306\0", b"pci17cb,1101\0"):
            self.assertEqual(self.dtb.count(token), 1)
            with self.assertRaisesRegex(ValueError, "unexpected PCIe probe DT change"):
                PKG["validate_dt"](self.dtb.replace(token, b"x" + token[1:]))

    def test_board_wiring_uses_the_expected_resources(self):
        tree = PKG["properties"](self.dtb)

        def node(symbol):
            return tree[tree["/__symbols__"][symbol].rstrip(b"\0").decode()]

        def cells(*values):
            return b"".join(node(v)["phandle"] if isinstance(v, str) else struct.pack(">I", v)
                            for v in values)

        rc, phy, intc = tree[RC], tree[PHY], node("intc")
        self.assertEqual(rc["phys"], cells("pcie2_phy"))
        self.assertEqual(phy["vdda-phy-supply"], cells("vreg_l5a_0p88"))
        self.assertEqual(phy["vdda-pll-supply"], cells("vreg_l9a_1p2"))
        self.assertEqual(rc["msi-map"], cells(0, "intc", 0, 4096))
        self.assertEqual(intc["msi-controller"], b"")
        self.assertEqual(intc["mbi-alias"], cells(0, 0x17a10000))
        self.assertEqual(intc["mbi-ranges"], cells(864, 32))
        self.assertEqual(rc["iommu-map"], cells(0, "apps_smmu", 0x1d00, 1, 0x100, "apps_smmu", 0x1d01, 1))
        self.assertEqual(rc["perst-gpios"], cells("tlmm", 85, 1))
        self.assertEqual(rc["wake-gpios"], cells("tlmm", 87, 0))
        pins = {"mdm2ap_default": (b"gpio1\0gpio3\0", "output-disable"),
                "mdm_ap2mdm_status_active": (b"gpio56\0", "output-high"),
                "mdm_ap2mdm_errfatal_active": (b"gpio57\0", "output-low")}
        self.assertEqual(rc["pinctrl-0"], cells("pcie2_default_state", *pins))
        for name, (numbers, direction) in pins.items():
            self.assertEqual(node(name)["pins"], numbers)
            self.assertEqual({k for k in node(name) if k.startswith("output-")}, {direction})


class LinkReadback(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.sysfs = Path(tmp.name)
        self.dt = self.sysfs / "firmware/devicetree/base"
        self.pci = self.sysfs / "bus/pci/devices"
        self.root = self.pci / "0002:00:00.0"
        self.slot = self.pci / "0002:01:00.0"
        self.block = self.sysfs / "module/kernel/parameters/module_blacklist"
        self.block.parent.mkdir(parents=True)
        self.block.write_bytes(BLOCK + b"\n")
        for name, value in {
            "/compatible": b"xiaomi,alioth\0qcom,sm8250\0", RC + "/status": b"okay\0",
            RC + "/linux,pci-domain": struct.pack(">I", 2), PORT + "/aspm-no-l0s": b"",
            PHY + "/status": b"okay\0", "/aliases/alioth-modem": EP.encode() + b"\0",
            EP + "/status": b"disabled\0", EP + "/compatible": b"pci17cb,0306\0",
            EP + "/reg": struct.pack(">5I", 0x10000, 0, 0, 0, 0),
        }.items():
            dest = self.dt / name.lstrip("/")
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(value)
        for path, node in ((self.root, PORT), (self.slot, EP)):
            path.mkdir(parents=True)
            (path / "of_node").symlink_to(self.dt / node.lstrip("/"))
        for name, value in (("vendor", "17cb"), ("device", "0306"),
                            ("subsystem_vendor", "17cb"), ("subsystem_device", "010c")):
            (self.slot / name).write_text(f"0x{value}\n")

    def snapshot(self):
        return READ["snapshot"](self.sysfs)

    def test_two_observations_and_return_to_daily(self):
        first, repeat, after = RECORD["observations"]
        self.assertEqual(first["link"]["stage"], "x55_visible_unbound")
        self.assertIs(first["link"]["subsystem_17cb_010c"], True)
        self.assertEqual(self.snapshot(), first["link"])
        self.assertEqual(self.snapshot(), repeat["link"])
        (self.dt / RC.lstrip("/") / "status").write_bytes(b"disabled\0")
        self.assertEqual(self.snapshot(), after["link"])
        self.assertEqual(after["link"], {"stage": "pcie2_disabled"})

    def test_board_tree_and_ownership_must_match(self):
        for name, value, stage in (
                ("/compatible", b"xiaomi,other\0", "board_unconfirmed"),
                (RC + "/status", b"", "controller_unconfirmed"),
                (RC + "/linux,pci-domain", bytes(4), "not_probe_tree"),
                (PHY + "/status", b"disabled\0", "not_probe_tree"),
                (PORT + "/aspm-no-l0s", b"\0", "not_probe_tree"),
                (EP + "/reg", bytes(20), "not_probe_tree"),
                (EP + "/status", b"okay\0", "not_probe_tree"),
                ("/aliases/alioth-modem", b"/wrong\0", "not_probe_tree")):
            path = self.dt / name.lstrip("/")
            with self.subTest(property=name):
                old = path.read_bytes()
                path.write_bytes(value)
                self.assertEqual(self.snapshot(), {"stage": stage})
                path.write_bytes(old)
        (self.slot / "of_node").unlink()
        (self.slot / "of_node").symlink_to(self.dt / PORT.lstrip("/"))
        self.assertEqual(self.snapshot()["stage"], "wrong_endpoint_or_tree")
        (self.dt / EP.lstrip("/") / "qcom,flashless").touch()
        self.assertEqual(self.snapshot(), {"stage": "not_probe_tree"})

    def test_exact_ids_or_incomplete_without_exporting_input(self):
        for name in ("vendor", "device", "subsystem_vendor", "subsystem_device"):
            path = self.slot / name
            original = path.read_bytes()
            with self.subTest(field=name):
                path.write_bytes(b"unexpected\n")
                result = self.snapshot()
                self.assertEqual(result["stage"], "wrong_endpoint_or_tree")
                self.assertNotIn("unexpected", json.dumps(result))
                path.write_bytes(b"x" * 257)
                self.assertEqual(self.snapshot()["stage"], "incomplete")
                path.unlink()
                self.assertEqual(self.snapshot()["stage"], "incomplete")
                path.write_bytes(original)

    def test_driver_and_policy_are_independent(self):
        for name in ("mhi_pci_generic", "alioth_sahara"):
            with self.subTest(module=name):
                path = self.sysfs / "module" / name
                path.mkdir()
                self.assertEqual(self.snapshot()["stage"], "unexpected_binding_or_policy")
                path.rmdir()
                self.block.write_text(name + "\n")
                self.assertEqual(self.snapshot()["stage"], "unexpected_binding_or_policy")
                self.block.write_bytes(BLOCK + b"\n")
        # An unresolved driver link still counts as a binding.
        (self.slot / "driver").symlink_to("absent")
        self.assertEqual(self.snapshot()["stage"], "unexpected_binding_or_policy")
        (self.slot / "driver").unlink()
        self.block.unlink()
        self.assertIsNone(self.snapshot()["kernel_block"])
        self.assertEqual(self.snapshot()["stage"], "incomplete")

    def test_readback_with_packed_device_trees(self):
        probe = PROBES[0] / "obj" / PKG["DT"]
        if not probe.is_file():
            self.skipTest("requires the X55 probe DTB")
        for blob, index in ((probe.read_bytes(), 0), (PKG["panel_base"]().dtb, 2)):
            tree = PKG["properties"](blob)
            for file in list(self.dt.rglob("*")):
                if not file.is_file():
                    continue
                path = "/" + "/".join(file.parent.relative_to(self.dt).parts)
                if file.name in tree.get(path, {}):
                    file.write_bytes(tree[path][file.name])
                else:
                    file.unlink()
            self.assertEqual(self.snapshot(), RECORD["observations"][index]["link"])

    def test_missing_and_disappearing_slot(self):
        present = READ["present"]
        for path, first in ((self.slot, True), (self.slot / "driver", False)):
            seen = iter((first, not first))
            with mock.patch.dict(READ["snapshot"].__globals__, {
                    "present": lambda p: next(seen) if p == path else present(p)}):
                self.assertEqual(self.snapshot()["stage"], "incomplete")
        self.slot.rename(self.pci / "0000:01:00.0")
        self.assertEqual(self.snapshot()["stage"], "endpoint_missing")
        self.root.rename(self.pci / "0000:00:00.0")
        self.assertEqual(self.snapshot()["stage"], "root_port_missing")
        self.pci.rename(self.sysfs / "offline")
        self.assertEqual(self.snapshot()["stage"], "incomplete")


if __name__ == "__main__":
    unittest.main()
