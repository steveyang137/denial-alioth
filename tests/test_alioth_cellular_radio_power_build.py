"""Verify the two power-gate header changes and replay synthetic control traffic."""
import json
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
SCRIPT = RADIO / "build_power.py"
with patch.object(sys, "path", sys.path.copy()):
    BUILD = runpy.run_path(str(SCRIPT))
PR, FLOW = BUILD["_pr"], BUILD["FLOW"]
OUTPUT = ROOT / "out/alioth-x55-radio-power-v1"
CHANGED = {"ipcr-wire.h", "pr-gates.h"}
GATES = runpy.run_path(str(Path(__file__).with_name("test_alioth_cellular_radio_pr_gates.py")))
FLAGS = tuple("test-power-gates.c" if arg == "test-pr-gates.c" else arg for arg in GATES["FLAGS"])
EXPECTED = "PASS power gates, one-shot transitions, current NAS evidence and 27/10 quotas\n"


class RadioPowerBuild(unittest.TestCase):
    def test_only_gate_headers_change_in_the_kernel_plan(self):
        def base_plan(work, kernel):
            ext = work / "ext"
            ext.mkdir()
            for name in PR.SOURCES:
                shutil.copyfile(RADIO / name, ext / name)
            return PR.SOURCES

        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            old = work / "flow"
            old.mkdir()
            FLOW["flow_sources"](old)
            with patch.dict(PR.BASE, {"plan": base_plan}):
                self.assertEqual(BUILD["plan"](work, None), BUILD["PINS"])
            new = work / "ext"
            self.assertEqual({p.name for p in new.iterdir()}, set(FLOW["PINS"]))
            self.assertEqual({name for name in FLOW["PINS"]
                              if (new / name).read_bytes() != (old / name).read_bytes()}, CHANGED)

    def test_reject_changed_patch_extra_targets_and_stale_pins(self):
        stage = BUILD["power_sources"]
        delta = (RADIO / "power-gates.patch").read_bytes()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "power-gates.patch"
            for extra, error in ((b"\n", "changed power patch"),
                                 (b"--- a/alioth_ipcr.c\n+++ b/alioth_ipcr.c\n", "patch targets")):
                path.write_bytes(delta + extra)
                pins = {"HERE": root}
                if error == "patch targets":
                    pins["PATCH_SHA"] = PR.digest(path.read_bytes())
                with tempfile.TemporaryDirectory() as work, patch.dict(stage.__globals__, pins), \
                        self.assertRaisesRegex(ValueError, error):
                    stage(Path(work))
        for name in BUILD["PINS"]:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp, \
                    patch.dict(BUILD["PINS"], {name: "0" * 64}), self.assertRaises(ValueError):
                stage(Path(tmp))

    def test_manifest_reports_exact_control_limits_and_keeps_flow_service(self):
        def profile(pins):
            info = {"format": "alioth-x55-radio-pr-v1", "sources_sha256": pins,
                    "file_service": {"service": 4096, "instance": 3, "read_only": True}}
            return {"manifest.json": json.dumps(info).encode(), "alioth_ipcr.ko": b"file_stats\0",
                    "SHA256SUMS": b"old"}

        with patch.object(PR, "build", return_value=profile(FLOW["PINS"])):
            previous = json.loads(FLOW["build"](None)["manifest.json"])
        with patch.object(PR, "build", return_value=profile(BUILD["PINS"])):
            files = BUILD["build"](None)
        self.assertEqual(BUILD["OUTPUT"], OUTPUT)
        self.assertEqual(files.pop("SHA256SUMS"), BUILD["STACK"]["sums"](files))
        info = json.loads(files["manifest.json"])
        self.assertEqual(info["format"], OUTPUT.name)
        self.assertEqual(info.keys() - previous.keys(), {"control"})
        for name in ("file_service", "flow_control", "presence_check"):
            self.assertEqual(info[name], previous[name], name)
        self.assertEqual(info["control"], {
            "max_transactions": 27, "max_pending_per_service": 10,
            "before_each_action": {
                "fresh_empty_samples": 2, "same_mode": True, "unrestricted": True,
                "immediately_preceding_nas_registration": [0, 2],
            },
            "temporary_low_power": {"from_mode": 5, "to_mode": 1, "max_attempts": 1},
            "online": {"from_mode": 1, "also_from_initial_mode": 3, "to_mode": 0, "max_attempts": 1},
            "scan": {"required_mode": 0, "max_attempts": 1},
        })
        with patch.object(PR, "build", return_value=profile(FLOW["PINS"])), \
                self.assertRaisesRegex(ValueError, "RAM service profile"):
            BUILD["build"](None)

    def stage(self, work):
        BUILD["power_sources"](work)
        with tempfile.TemporaryDirectory() as tmp:
            fixture = Path(tmp)
            panel = GATES["RadioPrGates"]().stage(fixture)
            for name in ("fixture.inc", "test-pr-gates.c"):
                shutil.copyfile(fixture / name, work / name)
        shutil.copyfile(RADIO / "test-power-gates.c", work / "test-power-gates.c")
        return panel

    def test_host_power_gates(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            self.stage(work)
            subprocess.run(["cc", *FLAGS], cwd=work, check=True, timeout=30)
            self.assertEqual(subprocess.check_output([work / "replay"], cwd=work,
                                                     text=True, timeout=10), EXPECTED)

    if os.environ.get("ALIOTH_X55_E2E") == "1":
        def test_arm64_power_gates(self):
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

        def test_two_kernel_builds_and_four_guests_keep_flow_isolation(self):
            subprocess.run([sys.executable, "-IB", SCRIPT, "--check"], cwd=ROOT, check=True, timeout=420)
            old, new = (json.loads((p / "manifest.json").read_bytes()) for p in (FLOW["OUTPUT"], OUTPUT))
            self.assertEqual(new["format"], OUTPUT.name)
            self.assertEqual(new["control"], BUILD["CONTROL"])
            for key in ("kernel", "boot_sha256", "channels", "default_enabled", "file_service",
                        "flow_control", "presence_check", "firmware_included", "network_channels",
                        "system_qrtr"):
                self.assertEqual(new[key], old[key], key)
            for key, changed in (("sources_sha256", CHANGED), ("modules_sha256", {"alioth_ipcr.ko"})):
                self.assertEqual(new[key].keys(), old[key].keys())
                self.assertEqual({k for k in new[key] if new[key][k] != old[key][k]}, changed)


if __name__ == "__main__":
    unittest.main()
