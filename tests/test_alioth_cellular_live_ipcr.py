"""Run the live X55 control callbacks against a synthetic, isolated MHI peer."""
import json
import os
from pathlib import Path
import runpy
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
LIVE = ROOT / "cellular/live/ipcr"
BUILD = runpy.run_path(str(LIVE / "build.py"))
WIRE = runpy.run_path(str(HERE / "test_alioth_cellular_radio_status_wire.py"))
FLOW = runpy.run_path(str(HERE / "test_alioth_cellular_radio_flow.py"))
FLAGS = tuple("test-live.c" if arg == "test-flow-transport.c" else arg for arg in FLOW["FLAGS"])
EXPECTED = (FLOW["BASE"]["TRANSPORT"]["EXPECTED"].replace("instance 3 version 1", "wire word 3") +
            """\
PASS four Python initialization paths, read-only order, monotonic 2 s and one-shot gates
PASS initialization and monitor errors, timeouts, slot/mode/registration loss, absent power
PASS matched direct/control RESUME_TX, all three 5/10 limits and shared file-port ambiguity
PASS 65574 successful transactions, 65535 to 1 wrap and terminal u32 counters
""")


class LiveIpcr(unittest.TestCase):
    def prefixes(self, work):
        """Use the phone library's exact request/response bytes up to signal."""
        power, status = WIRE["POWER"], WIRE["STATUS"]
        cases = []
        pair = power["PAIR"] + ["serving"]
        for mode in ("SHUTDOWN", "LOW", "OFFLINE", "ONLINE"):
            if mode == "SHUTDOWN":
                states, serving = power["MODES"], status["SERVING"]
                expected = pair + ["lower"] + pair + ["enable"]
            else:
                states = [power[mode]] * 2 + [power["ONLINE"]] * 2
                serving = status["SERVING"][1:]
                expected = pair if mode == "ONLINE" else pair + ["enable"]
            replay = status["StatusReplay"](work, mode=states, serving=serving)
            try:
                self.assertEqual(replay.trial.confirm_online(), "online")
                self.assertEqual(replay.trial.measure(1)[1:], ("searching", -78))
                self.assertEqual(replay.queries, expected + pair + ["signal"])
                self.assertEqual((replay.txn, replay.answers), (replay.closes, replay.closes))
                cases.append(struct.pack("<H", replay.txn) + replay.frames)
            finally:
                replay.service.close()
        return b"".join(cases)

    def stage(self, work):
        BUILD["live_sources"](work)
        with tempfile.TemporaryDirectory() as tmp:
            prior = Path(tmp)
            transport = FLOW["FlowTransport"]()
            self.addCleanup(transport.doCleanups)
            panel = transport.stage(prior)
            for name in ("fixture.inc", "test-pr-transport.c"):
                shutil.copyfile(prior / name, work / name)
        src = (work / "alioth_ipcr.c").read_text()
        callbacks = src[src.index("#define RADIO_RX"):src.index("static struct driver_attribute")]
        callbacks += src[src.index("static int radio_probe("):
                         src.index("static const struct mhi_device_id radio_channels")]
        self.assertIn('#include "pr-transport.h"', callbacks)
        self.assertIn("pr_route(mdev,", callbacks)
        (work / "callbacks.inc").write_text(callbacks)
        shutil.copyfile(LIVE / "test-live.c", work / "test-live.c")
        (work / "prefixes").write_bytes(self.prefixes(work))
        return panel

    def test_repeatable_external_sources(self):
        path = sys.path[:]
        again = runpy.run_path(str(LIVE / "build.py"))
        self.assertEqual(path, sys.path)
        self.assertEqual(set(BUILD["POWER"]["PINS"]), set(again["PINS"]))
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp)
            for profile in (BUILD, again, BUILD):
                profile["live_sources"](work)
                self.assertEqual(set(profile["PINS"]), {p.name for p in work.iterdir()})
            (work / "ipcr-wire.h").write_text("changed")
            with self.assertRaises(ValueError):
                again["live_sources"](work)
            other = work / "fresh"
            other.mkdir()
            BUILD["live_sources"](other)
            self.assertIn("ktime_get_ns()", (other / "pr-gates.h").read_text())

    def test_package_keeps_file_limits_and_disables_search(self):
        manifest = {"format": "alioth-x55-radio-pr-v1", "sources_sha256": BUILD["PINS"],
                    "file_service": {"service": 4096, "instance": 3, "read_only": True}}
        files = {"manifest.json": json.dumps(manifest).encode(), "SHA256SUMS": b"",
                 "alioth_ipcr.ko": b"file_stats\0"}
        with patch.object(BUILD["_pr"], "build", return_value=files):
            result = BUILD["build"](None)
        self.assertEqual(result.pop("SHA256SUMS"), BUILD["STACK"]["sums"](result))
        profile = json.loads(result["manifest.json"])
        self.assertEqual(profile["control"]["scan"], {"max_attempts": 0})
        self.assertTrue(profile["control"]["monitoring"]["read_only"])
        self.assertEqual(profile["control"]["max_pending_per_service"], 10)
        self.assertFalse(profile["file_service"]["persistent"])
        self.assertEqual(profile["file_service"]["max_bytes_per_object"], 131072)
        self.assertEqual(profile["flow_control"], BUILD["POWER"]["FLOW"]["FLOW"])

    def test_host_callbacks(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            self.stage(work)
            subprocess.run(["cc", *FLAGS], cwd=work, check=True, timeout=30)
            result = subprocess.check_output([work / "replay"], cwd=work,
                                             input=(work / "prefixes").read_bytes(), timeout=30)
            self.assertEqual(result.decode("ascii"), EXPECTED)

    if os.environ.get("ALIOTH_X55_E2E") == "1":
        def test_arm64_callbacks(self):
            with tempfile.TemporaryDirectory(dir=ROOT / "build") as tmp:
                work = Path(tmp)
                panel = self.stage(work)
                panel["pinned"](ROOT / "build/host-root/usr/bin/qemu-aarch64",
                                "05656008dd72be1c4bf700ffba54a3c6cdbcbde3b669cb16860f096ef3e5a381")
                panel["sandbox"](work, "--chdir", "/stage", "/usr/bin/aarch64-linux-gnu-gcc",
                                 "-static", *FLAGS)
                panel["sandbox"](work, "--chdir", "/stage", "/usr/bin/bash", "-euc",
                                 "qemu-aarch64 ./replay < prefixes > result")
                self.assertEqual((work / "result").read_text(), EXPECTED)


if __name__ == "__main__":
    unittest.main()
