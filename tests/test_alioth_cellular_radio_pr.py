"""In-memory synthetic FAT16 cases. The pinned factory sample is opt-in."""
import hashlib
import io
import json
import os
from pathlib import Path
import runpy
import struct
import subprocess
import sys
from types import MappingProxyType
import unittest
from unittest.mock import Mock, call, patch

ROOT = Path(__file__).resolve().parents[1]
HERE = ROOT / "cellular/radio"
PR = runpy.run_path(str(HERE / "pr_files.py"))
FIX = runpy.run_path(str(ROOT / "tests/test_alioth_stock_modem.py"))
BASE, UNIT = FIX["BASE"], FIX["SECTOR"]
record, long_record, chain = (FIX[k] for k in ("record", "long_record", "chain"))
SO = "so/long_profile_test.mbn"
HW = "mcfg/configs/mcfg_hw/"
SW = "mcfg/configs/mcfg_sw/"
PAYLOADS = {SO: b"A" * UNIT + b"B" * 21, HW + "shared.mbn": b"first",
            SW + "shared.mbn": b"second", HW + "empty.txt": b"", SW + "sample.dig": b"D" * 32}


def at(cluster):
    return BASE + (cluster - 2) * UNIT


def volume():
    data = FIX["volume"]()[:BASE].ljust(4185 * UNIT, b"\0")
    for number in (11, 12, 13, 14, 15, 19):
        chain(data, number, 0xffff)
    chain(data, 11, 19)

    def block(cluster, payload, pad=b"\0"):
        data[at(cluster):at(cluster + 1)] = payload.ljust(UNIT, pad)

    block(2, record("other", 3, True) + record("modem_pr", 4, True) + record("skip.bin", 5))
    block(4, record("so", 6, True) + record("mcfg", 7, True))
    block(7, record("configs", 8, True))
    block(8, record("mcfg_hw", 9, True) + record("mcfg_sw", 10, True))
    long = bytearray(long_record("Long_Profile_Test.mbn", "LONG~1.MBN", 11))
    struct.pack_into("<I", long, len(long) - 4, len(PAYLOADS[SO]))
    block(6, long)
    block(9, record("shared.mbn", 12, size=5) + record("empty.txt", 14, size=0))
    block(10, record("shared.mbn", 13, size=6) + record("sample.dig", 15, size=32))
    for cluster, payload in zip((11, 12, 13, 14, 15), PAYLOADS.values()):
        block(cluster, payload[:UNIT], b"!")
    block(19, PAYLOADS[SO][UNIT:], b"!")
    return data


def aggregate(value):
    data = json.dumps(value, sort_keys=True, separators=(",", ":")).encode("ascii")
    return hashlib.sha256(data).hexdigest()


def limits(size):
    sizes = {k: len(v) for k, v in PAYLOADS.items()}
    files = {k: dict(size=len(v), sha256=hashlib.sha256(v).hexdigest()) for k, v in PAYLOADS.items()}
    return {"_PR_VOLUME_BYTES": size, "PR_COUNT": len(files), "PR_BYTES": sum(sizes.values()),
            "_PR_LAYOUT": aggregate(sizes), "PR_SET_SHA256": aggregate(files)}


class DirectoryReads(io.FileIO):
    def read(self, n=-1):
        if n < 1 or (self.tell() >= BASE and self.tell() not in {at(i) for i in (2, 4, 6, 7, 8, 9, 10)}):
            raise AssertionError("unexpected data or sibling directory read")
        return super().read(n)


class PublicTree(unittest.TestCase):
    def setUp(self):
        self.data = volume()
        self.fd = os.memfd_create("synthetic-fat")
        self.addCleanup(os.close, self.fd)
        self.overrides = limits(len(self.data))
        self.enterContext(patch.dict(PR["pr_plan"].__globals__, self.overrides))

    def source(self, raw=None):
        data = self.data if raw is None else raw
        os.ftruncate(self.fd, len(data))
        self.assertEqual(os.pwrite(self.fd, data, 0), len(data))
        return self.enterContext(DirectoryReads(f"/proc/self/fd/{self.fd}", "rb"))

    def plan(self, raw=None):
        return PR["pr_plan"](self.source(raw), len(self.data))

    def test_metadata_before_ordered_verification_and_exact_reads(self):
        with patch.object(os, "pread", side_effect=AssertionError("early payload")):
            reader, plan = self.plan()
        self.assertEqual(list(plan), sorted(PAYLOADS))
        self.assertEqual(plan[SO], (UNIT + 21, (at(11), at(19))))
        self.assertEqual(plan[HW + "empty.txt"], (0, (at(14),)))
        with self.assertRaises(TypeError):
            plan[SO] = (0, ())
        with patch.object(os, "pread", wraps=os.pread) as read:
            files = PR["_pr_verify"](reader, plan)
            fd = reader.source.fileno()
            self.assertEqual(read.call_args_list, [call(fd, n, at(c)) for c, n in
                                                  ((12, 5), (15, 32), (13, 6), (11, UNIT), (19, 21))])
        with self.assertRaises(TypeError):
            files[SO] = files[HW + "shared.mbn"]
        for key, payload in PAYLOADS.items():
            self.assertEqual(PR["pr_read"](reader, files, key, 0, 4 << 20), payload)
            self.assertEqual(PR["pr_read"](reader, files, key, len(payload), 12), b"")
        self.assertEqual(PR["pr_read"](reader, files, SO, UNIT - 3, 7), b"AAABBBB")
        self.assertEqual(PR["pr_read"](reader, files, SO, 1, 0), b"")

    def test_service_reassembles_the_entire_verified_tree_including_empty_files(self):
        reader, plan = self.plan()
        files = PR["_pr_verify"](reader, plan)
        replay = runpy.run_path(str(HERE / "pr_reference.py"))["replay_service"]
        counts = replay(reader, files)
        self.assertEqual((counts["stat_done"], counts["completed"], counts["rrq"]), (5, 9, 14))
        self.assertEqual(counts["data_bytes"], sum(map(len, PAYLOADS.values())))
        self.assertEqual(counts["active"], 0)

    def test_client_rejects_repeated_prefix_in_place_of_second_segment(self):
        reader, plan = self.plan()
        files = PR["_pr_verify"](reader, plan)
        module = runpy.run_path(str(HERE / "pr_reference.py"))
        service = module["SERVICE"]["PrService"]
        instances = []
        def wrong_offset(reader, files, path, offset, count):
            return PR["pr_read"](reader, files, path, 0, count)
        def record(*args):
            instances.append(service(*args))
            return instances[-1]
        with patch.dict(module["SERVICE"], PrService=record), \
                patch.dict(service._receive.__globals__, pr_read=wrong_offset), \
                self.assertRaises(ValueError):
            module["replay_service"](reader, files)
        self.assertTrue(instances[0].closed)

    def test_reject_trimmed_writable_and_wrong_length(self):
        with self.assertRaises(ValueError):
            self.plan(self.data[:at(20)])
        with self.assertRaises(ValueError):
            PR["pr_plan"](self.source(), len(self.data) - 1)
        for mode in ("r+b", "rb"):
            with io.FileIO(os.dup(self.fd), mode) as writable, self.assertRaises(ValueError):
                PR["pr_plan"](writable, len(self.data))
        with self.assertRaises(ValueError):
            with PR["pr_prepare"]():
                self.fail("standalone code opened a handset")

    def test_reject_cycle_overlap_ignored_links_and_wrong_cluster_count(self):
        for index, link in ((11, 11), (11, 12), (11, 0xfff7), (11, 0xffff), (14, 19),
                            (3, 14), (5, 7), (3, 19), (19, 14), (4, 4), (4, 6)):
            raw = self.data.copy()
            chain(raw, index, link)
            with self.subTest(index=index, link=link), self.assertRaises(ValueError):
                self.plan(raw)
        for pos in (at(6) + 13, at(6) + 64 + 20, at(10) + 11, FIX["FAT2"] + 22):
            raw = self.data.copy()
            raw[pos] ^= 1
            with self.subTest(pos=pos), self.assertRaises(ValueError):
                self.plan(raw)

    def test_reject_wrong_tree_size_and_names_before_payload(self):
        for pos, entry in [
                (at(4), record("so", 3, True)),
                (at(9), record("shared.mbn", 12, size=4)),
                (at(10), record("another.mbn", 13, size=6)),
                (at(10) + 32, record("SHARED.MBN", 15, size=32)),
                (at(10) + 32, long_record("sample.dig", "SHARED.MBN", 15)),
                (at(6), long_record("../other.mbn", "OTHER.MBN", 11)),
                (at(6), long_record("mixed\\name.mbn", "OTHER.MBN", 11)),
                (at(6), long_record("Key.mbn", "OTHER.MBN", 11))]:
            raw = self.data.copy()
            raw[pos:pos + len(entry)] = entry
            with self.subTest(pos=pos), patch.object(os, "pread", side_effect=AssertionError("early read")), \
                    self.assertRaises(ValueError):
                self.plan(raw)

    def test_reject_forged_tables_invalid_keys_and_out_of_range_reads(self):
        reader, plan = self.plan()
        files = PR["_pr_verify"](reader, plan)
        other, _ = self.plan()
        read = PR["pr_read"]
        with patch.object(os, "pread", side_effect=AssertionError("unexpected read")):
            for source, mapping in ((reader, plan), (reader, MappingProxyType(dict(files))), (other, files)):
                with self.assertRaises(ValueError):
                    read(source, mapping, SO, 0, 1)
            for key in ("../" + SO, "/" + SO, SO.upper(), "modem_pr/" + SO, "so", SO + "\0",
                        "so//long_profile_test.mbn", "so/long~1.mbn", "skip.bin", b"binary", None):
                with self.subTest(key=key), self.assertRaises(ValueError):
                    read(reader, files, key, 0, 1)
            for start, count in ((-1, 1), (len(PAYLOADS[SO]) + 1, 1), (True, 1), (0, False),
                                 (0, -1), (0, (4 << 20) + 1)):
                with self.assertRaises(ValueError):
                    read(reader, files, SO, start, count)

    def test_change_outside_requested_slice_stops_delivery(self):
        reader, plan = self.plan()
        files = PR["_pr_verify"](reader, plan)
        os.pwrite(self.fd, b"X", at(19) + 19)
        with self.assertRaises(ValueError):
            PR["pr_read"](reader, files, SO, 0, 1)
        with self.assertRaises(ValueError):
            PR["_pr_verify"](reader, plan)
        os.ftruncate(self.fd, at(19))
        with self.assertRaises(ValueError):
            PR["pr_read"](reader, files, SO, 0, 1)

    def test_only_checked_slot_descriptor_in_composed_library(self):
        bundle = runpy.run_path(str(HERE.parent / "firmware/bundle.py"))
        env = {}
        exec(bundle["trial_library"]() + "\n" + (HERE / "pr_files.py").read_text(), env)
        src = self.source()
        env.update(self.overrides, MODEM_BYTES=len(self.data), handset=Mock(), supply=Mock(),
                   partition=Mock(return_value="synthetic"), open_source=Mock(return_value=src))
        with self.assertRaisesRegex(RuntimeError, "simulation"):
            with env["pr_prepare"]() as (reader, files):
                self.assertEqual(env["pr_read"](reader, files, SO, 0, 1), b"A")
                raise RuntimeError("simulation")
        self.assertTrue(src.closed)
        env["handset"].assert_called_once_with(trial=True)
        env["partition"].assert_called_once_with("modem_b")
        env["open_source"].assert_called_once_with("synthetic")
        with self.assertRaises(ValueError):
            env["pr_read"](reader, files, SO, 0, 1)

    def test_offline_reference_rejects_path_arguments(self):
        run = subprocess.run([sys.executable, "-IB", HERE / "pr_reference.py", "example.img"],
                             capture_output=True, timeout=5)
        self.assertNotEqual(run.returncode, 0)
        self.assertEqual(run.stdout, b"")
        self.assertIn(b"No arguments accepted", run.stderr)

    if os.environ.get("ALIOTH_X55_E2E") == "1":
        def test_pinned_public_reference_aggregate_only(self):
            run = subprocess.run([sys.executable, "-IB", HERE / "pr_reference.py"], capture_output=True,
                                 text=True, timeout=30, check=True)
            self.assertEqual(run.stderr, "")
            self.assertEqual(json.loads(run.stdout), {"file_count": 338, "total_bytes": 38698738,
                                                      "set_sha256": PR["PR_SET_SHA256"]})


if __name__ == "__main__":
    unittest.main()
