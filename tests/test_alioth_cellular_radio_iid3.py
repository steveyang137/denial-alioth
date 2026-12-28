"""Replay the raw-instance candidate with synthetic MHI frames and no handset."""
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
RADIO = ROOT / "cellular/radio"
SCRIPT = RADIO / "build_iid3.py"
with patch.object(sys, "path", sys.path.copy()):
    IID3 = runpy.run_path(str(SCRIPT))
    PR = runpy.run_path(str(RADIO / "build_pr.py"))
STACK = IID3["STACK"]
TRANSPORT = runpy.run_path(str(Path(__file__).with_name("test_alioth_cellular_radio_pr_transport.py")))
GATES = runpy.run_path(str(Path(__file__).with_name("test_alioth_cellular_radio_pr_gates.py")))


class RadioIid3(unittest.TestCase):
    def test_only_new_server_instance_field_changes(self):
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            pr, iid3 = Path(a), Path(b)
            IID3["iid3_sources"](iid3)
            PR["pr_sources"](pr)
            self.assertEqual({p.name for p in iid3.iterdir()}, set(IID3["PR_SOURCES"]))
            for name in IID3["PR_SOURCES"]:
                old, new = (pr / name).read_bytes(), (iid3 / name).read_bytes()
                if name == "pr-transport.h":
                    self.assertEqual(old, (RADIO / name).read_bytes())
                    self.assertEqual(old.count(b"0x301"), 1)
                    old = old.replace(b"0x301", b"0x00000003").replace(
                        b"version 1, instance 3", b"complete instance word")
                self.assertEqual(new, old, name)
            with self.assertRaisesRegex(ValueError, "fresh PR"):
                IID3["iid3_sources"](pr)
            self.assertEqual((pr / "pr-transport.h").read_bytes(), (RADIO / "pr-transport.h").read_bytes())

    def test_refuse_drift_in_any_staged_source(self):
        for name in IID3["PR_SOURCES"]:
            def altered(work):
                PR["pr_sources"](work)
                with (work / name).open("ab") as f:
                    f.write(b"\n")
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp, \
                    patch.dict(IID3["iid3_sources"].__globals__, {"_stage_pr": altered}), \
                    self.assertRaisesRegex(ValueError, "changed input"):
                IID3["iid3_sources"](Path(tmp))

    def replay(self, work, suite, case, arm64=False):
        # Use the original synthetic peer and its callback extraction. Verify
        # that every source embedded by the fixture matches the new candidate.
        panel = suite[case]().stage(work)
        with tempfile.TemporaryDirectory() as tmp:
            candidate = Path(tmp)
            IID3["iid3_sources"](candidate)
            for src in candidate.iterdir():
                target = work / src.name
                if src.name == "pr-transport.h":
                    target.write_bytes(src.read_bytes())
                else:
                    self.assertEqual(target.read_bytes(), src.read_bytes())
        expected = suite["EXPECTED"]
        if suite is TRANSPORT:
            test = work / "test-pr-transport.c"
            raw = test.read_text()
            self.assertEqual(raw.count("4096, 0x301, 1, 0x5000"), 1)
            raw = raw.replace("4096, 0x301, 1, 0x5000", "4096, 3, 1, 0x5000")
            test.write_text(raw.replace("instance 3 version 1", "raw instance 3"))
            expected = expected.replace("instance 3 version 1", "raw instance 3")
        if arm64:
            panel["pinned"](ROOT / "build/host-root/usr/bin/qemu-aarch64",
                            "05656008dd72be1c4bf700ffba54a3c6cdbcbde3b669cb16860f096ef3e5a381")
            panel["sandbox"](work, "--chdir", "/stage", "/usr/bin/aarch64-linux-gnu-gcc",
                             "-static", *suite["FLAGS"])
            panel["sandbox"](work, "--chdir", "/stage", "/usr/bin/bash", "-euc",
                             "qemu-aarch64 ./replay > result")
            result = (work / "result").read_text()
        else:
            subprocess.run(["cc", *suite["FLAGS"]], cwd=work, check=True, timeout=30)
            result = subprocess.check_output([work / "replay"], cwd=work, text=True, timeout=10)
        self.assertEqual(result, expected)

    def test_raw_instance_transport_and_unchanged_gates(self):
        for suite, case in ((TRANSPORT, "RadioPrTransport"), (GATES, "RadioPrGates")):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as tmp:
                self.replay(Path(tmp), suite, case)

    def test_staged_plan_and_manifest_agree(self):
        def base_plan(work, kernel):
            (work / "ext").mkdir()
            return PR["SOURCES"]
        with tempfile.TemporaryDirectory() as tmp, patch.dict(IID3["_pr"].BASE, {"plan": base_plan}):
            sources = IID3["plan"](Path(tmp), None)
        self.assertEqual(sources, IID3["PR_SOURCES"] | {"pr-transport.h": IID3["IID3_SHA"]})
        manifest = {"format": "alioth-x55-radio-pr-v1", "sources_sha256": sources,
                    "file_service": {"service": 4096, "instance": 3, "read_only": True}}
        fake = {"manifest.json": json.dumps(manifest).encode(), "SHA256SUMS": b"old",
                "alioth_ipcr.ko": b"synthetic"}
        with patch.object(IID3["_pr"], "build", return_value=fake.copy()):
            files = IID3["build"](None)
        self.assertEqual(files.pop("SHA256SUMS"), STACK["sums"](files))
        info = json.loads(files["manifest.json"])
        self.assertEqual(info["format"], "alioth-x55-radio-iid3-v1")
        self.assertEqual(info["file_service"], {"service": 4096, "wire_instance": 3, "read_only": True})
        manifest["sources_sha256"] = IID3["PR_SOURCES"]
        fake["manifest.json"] = json.dumps(manifest).encode()
        with patch.object(IID3["_pr"], "build", return_value=fake), \
                self.assertRaisesRegex(ValueError, "IID3 service profile"):
            IID3["build"](None)

    def test_only_matching_builds_can_publish_to_separate_directory(self):
        output = ROOT / "out/alioth-x55-radio-iid3-v1"
        for flag, match in (("", False), ("--test", True), ("--check", True), ("", True)):
            files = {"SHA256SUMS": b"synthetic"}
            build = Mock(side_effect=[files, files if match else {}])
            publish = Mock()
            with self.subTest(flag=flag, match=match), patch.dict(STACK, {"publish": publish}), \
                    patch.dict(IID3["main"].__globals__, {"build": build}), \
                    patch.object(sys, "argv", [str(SCRIPT)] + ([flag] if flag else [])), \
                    patch("builtins.print"):
                if match:
                    IID3["main"]()
                else:
                    with self.assertRaisesRegex(ValueError, "builds differ"):
                        IID3["main"]()
                self.assertEqual([c.args[0] for c in build.call_args_list], list(STACK["KERNELS"]))
                if match and flag != "--test":
                    publish.assert_called_once_with(output, files, flag == "--check")
                else:
                    publish.assert_not_called()

    if os.environ.get("ALIOTH_X55_E2E") == "1":
        def test_two_identical_builds_and_four_guests(self):
            subprocess.run([sys.executable, "-IB", SCRIPT, "--check"],
                           cwd=ROOT, check=True, timeout=420)

        def test_arm64_raw_instance_transport_and_unchanged_gates(self):
            for suite, case in ((TRANSPORT, "RadioPrTransport"), (GATES, "RadioPrGates")):
                with self.subTest(case=case), tempfile.TemporaryDirectory(dir=ROOT / "build") as tmp:
                    self.replay(Path(tmp), suite, case, arm64=True)


if __name__ == "__main__":
    unittest.main()
