"""Offline RAM service build checks with synthetic changes and mocked modules."""
from difflib import unified_diff
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
RADIO = ROOT / "cellular/radio"
SCRIPT = RADIO / "build_ram.py"
with patch.object(sys, "path", sys.path.copy()):
    RAM = runpy.run_path(str(SCRIPT))
TRAY, PR, STACK = RAM["TRAY"], RAM["_pr"], RAM["STACK"]
OUTPUT = ROOT / "out/alioth-x55-radio-ram-v1"
SERVICE = {
    "service": 4096, "wire_instance": 3, "modem_pr_read_only": True,
    "ram_read_write": ["/readwrite/mcfg.tmp", "/readwrite/server_check.txt"],
    "max_bytes_per_object": 131072, "locked_memory": True, "persistent": False,
}


def synthetic_patch(root):
    baseline = root / "tray"
    baseline.mkdir()
    TRAY["tray_sources"](baseline)
    delta = []
    pins = {"HERE": root}
    for name, key in (("alioth_ipcr.c", "RAM_CLIENT_SHA"), ("pr-transport.h", "RAM_TRANSPORT_SHA")):
        original = (baseline / name).read_text()
        new = "/* synthetic change */\n" + original
        pins[key] = PR.digest(new.encode())
        delta.extend(unified_diff(original.splitlines(True), new.splitlines(True),
                                  "a/" + name, "b/" + name))
    raw = "".join(delta).encode()
    (root / "ram-transport.patch").write_bytes(raw)
    return pins | {"RAM_PATCH_SHA": PR.digest(raw)}


class RadioRamBuild(unittest.TestCase):
    def test_pinned_source_stage_and_root_only_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            RAM["ram_sources"](work)
            self.assertEqual({p.name: PR.digest(p.read_bytes()) for p in work.iterdir()},
                             RAM["source_pins"]())
            client = (work / "alioth_ipcr.c").read_text()
            self.assertEqual(client.count("__ATTR(file_stats, 0400, file_stats_show, NULL)"), 1)
            self.assertEqual(client.count("&driver_attr_file_stats.attr,"), 1)
            transport = (work / "pr-transport.h").read_text()
            self.assertEqual(transport.count('"/readwrite/'), 2)
            for path in SERVICE["ram_read_write"]:
                self.assertIn(f'"{path}"', transport)

    def test_preserve_wire_and_gates_in_kernel_plan(self):
        def base_plan(work, kernel):
            ext = work / "ext"
            ext.mkdir()
            for name in PR.SOURCES:
                shutil.copyfile(RADIO / name, ext / name)
            return PR.SOURCES

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pins = synthetic_patch(root)
            with patch.dict(RAM["ram_sources"].__globals__, pins), patch.dict(PR.BASE, {"plan": base_plan}):
                self.assertEqual(RAM["plan"](root, None), RAM["source_pins"]())
            for name in RAM["source_pins"]():
                old = (root / "tray" / name).read_bytes()
                current = (root / "ext" / name).read_bytes()
                self.assertEqual(current != old, name in ("alioth_ipcr.c", "pr-transport.h"))

    def test_reject_drift_or_additional_targets_before_installing_sources(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pins = synthetic_patch(root)
            stage = root / "candidate"
            stage.mkdir()
            for key in ("RAM_CLIENT_SHA", "RAM_TRANSPORT_SHA", "RAM_PATCH_SHA"):
                with self.subTest(pin=key), patch.dict(RAM["ram_sources"].__globals__, pins | {key: "0" * 64}), \
                        self.assertRaises(ValueError):
                    RAM["ram_sources"](stage)
                self.assertEqual(list(stage.iterdir()), [])
            path = root / "ram-transport.patch"
            patch_data = path.read_bytes()
            for raw in (patch_data + b"--- a/pr-gates.h\n+++ b/pr-gates.h\n",
                        patch_data.replace(b"+++ b/alioth_ipcr.c", b"+++ b/ipcr-wire.h")):
                path.write_bytes(raw)
                pins["RAM_PATCH_SHA"] = PR.digest(raw)
                with patch.dict(RAM["ram_sources"].__globals__, pins), \
                        self.assertRaisesRegex(ValueError, "patch targets"):
                    RAM["ram_sources"](stage)
                self.assertEqual(list(stage.iterdir()), [])

    def test_pr_builder_checks_stats_in_both_guests_and_preserves_tray_policy(self):
        # Keep the real PR build flow, replacing only kernel and guest tools.
        def inspect_guest(ext, *, source):
            text = source.read_text()
            self.assertIn("CHECK(!close(config));", text)
            self.assertEqual(text.count('!stat(IPCR "file_stats", &st) && S_ISREG(st.st_mode)'), 1)
            self.assertIn("st.st_uid == 0 && (st.st_mode & 07777) == 0400", text)
            self.assertIn('absent("/sys/module/qrtr");', text)

        digest = PR.digest
        pci = "92eb4e56a0f0ab71af0ddfeeb888ad55334a77d414fa2520d9c9ed1b70704ee7"
        modules = {"alioth_ipcr.ko": b"configuration\0file_stats\0",
                   "alioth_x55_pci.ko": b"mock PCI", "alioth_sahara.ko": b"mock Sahara"}
        guests = Mock(side_effect=["daily", "rebuilt"])
        with tempfile.TemporaryDirectory() as tmp:
            boot = Path(tmp) / "boot"
            boot.write_bytes(b"test")
            base = {"BOOT": boot, "BOOT_SHA": digest(b"test"), "exercise": guests,
                    "validate": Mock(return_value=modules.copy())}
            with patch.dict(PR.BASE, base), patch.dict(STACK, {"BUILD": tmp, "compile_modules": Mock()}), \
                    patch.object(PR, "plan", return_value=RAM["source_pins"]()), \
                    patch.object(PR, "digest", lambda b: pci if b == b"mock PCI" else digest(b)), \
                    patch.dict(RAM["ram_guest_init"].__globals__, {"_guest_init": inspect_guest}):
                files = RAM["build"]("mock kernel")
        self.assertEqual([c.args[3] for c in guests.call_args_list], [True, False])
        self.assertEqual(files.pop("SHA256SUMS"), STACK["sums"](files))
        info = json.loads(files.pop("manifest.json"))
        self.assertEqual(files, modules)
        self.assertEqual(info["format"], OUTPUT.name)
        self.assertEqual(info["file_service"], SERVICE)
        self.assertEqual(info["presence_check"], {
            "consecutive_samples": 2, "physical_absent": 2, "logical_slots": 2,
            "logical_states": ["absent", "error_no_atr"], "applications": 0,
        })
        self.assertEqual(info["network_channels"], [])
        self.assertFalse(info["default_enabled"] or info["system_qrtr"] or info["firmware_included"])

    def test_reject_old_transport_or_absent_stats(self):
        for missing in (True, False):
            sources = RAM["source_pins"]()
            if not missing:
                sources["pr-transport.h"] = TRAY["IID3"]["IID3_SHA"]
            info = {"format": "alioth-x55-radio-pr-v1", "sources_sha256": sources,
                    "file_service": {"service": 4096, "instance": 3, "read_only": True}}
            files = {"manifest.json": json.dumps(info).encode(),
                     "alioth_ipcr.ko": b"" if missing else b"file_stats\0"}
            with patch.object(PR, "build", return_value=files), \
                    self.assertRaisesRegex(ValueError, "RAM service profile"):
                RAM["build"](None)

    def test_publication_requires_two_matching_builds(self):
        for args, match in (([], False), (["--test"], True), (["--check"], True), ([], True)):
            files = {"SHA256SUMS": b"synthetic"}
            build = Mock(side_effect=[files, files if match else {}])
            publish = Mock()
            with self.subTest(args=args, match=match), patch.dict(STACK, {"publish": publish}), \
                    patch.dict(RAM["main"].__globals__, {"build": build}), patch("builtins.print"), \
                    patch.object(sys, "argv", [str(SCRIPT), *args]):
                if match:
                    RAM["main"]()
                else:
                    with self.assertRaisesRegex(ValueError, "builds differ"):
                        RAM["main"]()
                self.assertEqual([c.args[0] for c in build.call_args_list], list(STACK["KERNELS"]))
                if match and "--test" not in args:
                    publish.assert_called_once_with(OUTPUT, files, "--check" in args)
                else:
                    publish.assert_not_called()

    if os.environ.get("ALIOTH_X55_E2E") == "1":
        def test_rebuild_and_compare_four_guests_and_locked_bundle(self):
            subprocess.run([sys.executable, "-IB", SCRIPT, "--check"], cwd=ROOT, check=True, timeout=420)
            entries = (ROOT / "metadata/alioth-candidates.sha256").read_text().splitlines()
            locked = {Path(name).name: sha for sha, name in (line.split() for line in entries)
                      if (ROOT / name).parent == OUTPUT}
            self.assertEqual({p.name: PR.digest(p.read_bytes()) for p in OUTPUT.iterdir()}, locked)
            self.assertEqual(json.loads((OUTPUT / "manifest.json").read_bytes())["file_service"], SERVICE)


if __name__ == "__main__":
    unittest.main()
