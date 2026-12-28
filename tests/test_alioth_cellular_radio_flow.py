"""Pin the flow-only delta and replay fragmented transfers without a device."""
import ast
import hashlib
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
BASE = runpy.run_path(str(Path(__file__).with_name("test_alioth_cellular_radio_ram_transport.py")))
SIM = runpy.run_path(str(Path(__file__).with_name("test_alioth_cellular_radio_ram_probe.py")))
with patch.object(sys, "path", sys.path.copy()):
    BUILD = runpy.run_path(str(RADIO / "build_flow.py"))
BUNDLE = runpy.run_path(str(RADIO / "bundle_flow.py"))
FLAGS = tuple("test-flow-transport.c" if s == "test-ram-transport.c" else s for s in BASE["FLAGS"])
EXPECTED = (BASE["TRANSPORT"]["EXPECTED"].replace("instance 3 version 1", "wire word 3") +
            """\
PASS direct and control ports, duplicates and closed transfers
PASS no short, mixed-port, wrong-node, wrong-client or ambiguous release
PASS stalled final fragment, distinct credit, MHI and lock counts, exact retry
""")
IDLE = " ".join(["0"] * 13) + "\n"


def definitions(src):
    return {node.name: ast.dump(node) for node in ast.parse(src).body
            if isinstance(node, (ast.FunctionDef, ast.ClassDef))}


class FlowTransport(unittest.TestCase):
    def stage(self, work):
        with tempfile.TemporaryDirectory() as tmp:
            baseline = Path(tmp)
            trial = BASE["RamTransport"]()
            self.addCleanup(trial.doCleanups)
            panel = trial.stage(baseline)
            BUILD["flow_sources"](work)
            self.assertEqual(set(p.name for p in work.iterdir()), set(BUILD["PINS"]))
            for name in BUILD["PINS"]:
                if name != "pr-transport.h":
                    self.assertEqual((work / name).read_bytes(), (baseline / name).read_bytes())
            for name in ("callbacks.inc", "fixture.inc", "test-pr-transport.c"):
                shutil.copyfile(baseline / name, work / name)
        shutil.copyfile(RADIO / "test-flow-transport.c", work / "test-flow-transport.c")
        return panel

    def test_host_control_resume_and_fragment_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            self.stage(work)
            subprocess.run(["cc", *FLAGS], cwd=work, check=True, timeout=30)
            self.assertEqual(subprocess.check_output([work / "replay"], cwd=work,
                                                     text=True, timeout=10), EXPECTED)

    def test_change_preserves_file_permissions_and_supervision(self):
        previous = BUNDLE["RAM"]["ram_library"]()
        src = BUNDLE["flow_library"]()
        old, new = definitions(previous), definitions(src)
        self.assertEqual(new.keys() - old.keys(), {"parse_ram_counts"})
        self.assertEqual([k for k in old if new[k] != old[k]], ["ram_stats"])
        self.assertEqual(hashlib.sha256(previous.encode()).hexdigest(), BUNDLE["PREVIOUS"])
        state = {}
        exec(src, state)
        entries = (ROOT / "metadata/alioth-candidates.sha256").read_text().splitlines()
        modules = {Path(path).name: sha for sha, path in (line.split() for line in entries)
                   if path.startswith("out/alioth-x55-radio-flow-v1/") and path.endswith(".ko")}
        self.assertEqual(state["RADIO_MODULES"], modules)
        self.assertEqual(state["PR_LIMIT"], 405)
        self.assertEqual(state["RAM_LIMIT"], 131072)
        self.assertEqual(BUILD["FLOW"]["confirm_at"], 5)
        self.assertEqual(BUILD["FLOW"]["stop_at"], 10)
        self.assertEqual(BUILD["FLOW"]["resume_min_bytes"], 20)

    def test_flow_counts_preserve_the_control_decisions_and_timing(self):
        src = BUNDLE["flow_library"]()
        for opts in ({"mode": SIM["OFFLINE"], "enable": 52}, {},
                     {"mode": SIM["ONLINE"]}, {"unplug": 38}, {"scan_delay": 299.9},
                     {"physical": SIM["OLD"]["physical"](0, 0)}):
            with self.subTest(opts=opts), patch.dict(SIM["MemoryReplay"].__init__.__globals__, {"LIB": src}):
                r = SIM["MemoryReplay"](**opts)
                r.lib["status"] = lambda path: r.counters(path) + IDLE
                if "unplug" in opts:
                    with self.assertRaises(r.lib["TrialStop"]):
                        r.run()
                    self.assertFalse(r.queries)
                    self.assertTrue(r.service.closed)
                    continue
                end = r.run()
                self.assertGreaterEqual(r.rows("card")[0]["ms"], 45000)
                self.assertEqual(end["scan_sent"], "enable" not in opts and "physical" not in opts)
                self.assertEqual(end["enable_sent"], opts.get("mode") != SIM["ONLINE"] and
                                 "physical" not in opts)
                self.assertLessEqual(r.queries.count("scan"), 1)
                self.assertLessEqual(r.queries.count("enable"), 1)
                self.assertEqual(r.rows("pr_final")[0]["tx_blocked"], "none")

    def test_shutdown_with_nas_searching_blocks_both_actions(self):
        # Replay the phase sequence, with no network or card identifiers.
        tray = SIM["OLD"]
        mode = tray["field"](1, b"\x05")
        searching = tray["field"](1, b"\x02" + bytes(4))
        with patch.dict(SIM["MemoryReplay"].__init__.__globals__,
                        {"LIB": BUNDLE["flow_library"]()}):
            r = SIM["MemoryReplay"](mode=mode, serving=searching, signal=74, strength=b"")
            r.lib["status"] = lambda path: r.counters(path) + IDLE
            end = r.run()
        self.assertEqual([q["mode"] for q in r.rows("mode")], ["shutting_down"] * 5)
        self.assertEqual([q["registration"] for q in r.rows("serving")], ["searching"] * 2)
        self.assertTrue(all(q["card0"] == q["card1"] == "absent" for q in r.rows("physical")))
        self.assertEqual((end["sent"], end["answers"]), (21, 21))
        self.assertFalse(set(r.queries) & {"enable", "scan"})
        self.assertFalse(end["empty_confirmed"] or end["received_power"])

    def test_atomic_stats_and_three_wait_causes(self):
        state = {}
        exec(BUNDLE["flow_library"](), state)
        first = SIM["CLEAR"]
        for line, expected in (("0 0 0 0 0 0 1 10 9 3 0 0 1\n", "qrtr"),
                               ("1 0 0 0 0 0 2 10 9 0 3 0 2\n", "mhi"),
                               ("1 0 0 0 0 0 2 10 9 0 0 3 3\n", "device"),
                               ("0 1 0 0 0 0 1 11 10 1 0 0 0\n", "none")):
            state["status"] = lambda _: first + line
            out = state["ram_stats"]()
            self.assertEqual(out["tx_blocked"], expected)
            self.assertEqual(out["tx_queued"], out["tx_data_queued"] + 1)
        for bad in ("", IDLE[:-1], IDLE * 2, IDLE + "extra", IDLE[:-2] + "4\n",
                    "0 0 0 0 0 0 2 9 8 0 0 0 0\n", "0 2 0 0 0 0 1 10 9 0 0 0 0\n",
                    "0 0 0 0 0 0 0 0 1 0 0 0 0\n", "0 0 0 0 0 0 0 0 0 1 0 0 2\n",
                    "4294967296" + IDLE[1:]):
            state["status"] = lambda _: first + bad
            with self.assertRaises(state["TrialStop"]):
                state["ram_stats"]()

    if os.environ.get("ALIOTH_X55_E2E") == "1":
        def test_arm64_control_resume_and_fragment_retry(self):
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

        def test_reproducible_control_profile_and_four_guests(self):
            subprocess.run([sys.executable, "-IB", RADIO / "build_flow.py", "--check"],
                           cwd=ROOT, check=True, timeout=420)
            output = BUILD["OUTPUT"]
            previous = BUILD["RAM"]["OUTPUT"]
            old, new = (json.loads((p / "manifest.json").read_text()) for p in (previous, output))
            self.assertEqual(new["flow_control"], BUILD["FLOW"])
            self.assertEqual(new["format"], output.name)
            for k in ("boot_sha256", "channels", "default_enabled", "file_service", "presence_check",
                      "firmware_included", "network_channels", "system_qrtr"):
                self.assertEqual(new[k], old[k])
            for section, diff in (("sources_sha256", "pr-transport.h"), ("modules_sha256", "alioth_ipcr.ko")):
                self.assertEqual(new[section].keys(), old[section].keys())
                self.assertEqual([k for k in new[section] if new[section][k] != old[section][k]], [diff])


if __name__ == "__main__":
    unittest.main()
