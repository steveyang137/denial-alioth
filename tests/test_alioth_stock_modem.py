"""Anonymous FAT16 geometry and synthetic OEM names. Never export the reference."""
import hashlib
import io
from pathlib import Path
import runpy
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
TEST = runpy.run_path(str(ROOT / "scripts/check-alioth-stock-modem.py"))
FW = TEST["FW"]
SECTOR = 512
FAT2 = SECTOR * 18
BASE = SECTOR * 36


def record(label, cluster, directory=False, size=1):
    name, _, suffix = label.upper().partition(".")
    item = bytearray(32)
    item[:11] = f"{name:<8}{suffix:<3}".encode()
    item[11] = 16 if directory else 32
    struct.pack_into("<HI", item, 26, cluster, 0 if directory else size)
    return item


def long_record(label, short, cluster):
    entry = record(short, cluster)
    checksum = 0
    for b in entry[:11]:
        checksum = (((checksum & 1) << 7) + (checksum >> 1) + b) & 255
    frames = []
    for i in range(0, len(label), 13):
        text = label[i:i + 13]
        if len(text) != 13:
            text = (text + "\0").ljust(13, "\uffff")
        frame = bytearray(32)
        name = text.encode("utf-16-le")
        frame[0], frame[11], frame[13] = len(frames) + 1, 15, checksum
        frame[1:11], frame[14:26], frame[28:32] = name[:10], name[10:22], name[22:]
        frames.append(frame)
    frames[-1][0] |= 64
    return b"".join(reversed(frames)) + entry


def chain(data, index, value):
    for start in (SECTOR, FAT2):
        struct.pack_into("<H", data, start + 2 * index, value)


def volume():
    data = bytearray(BASE + 9 * SECTOR)
    struct.pack_into("<HBHBHHBH", data, 11, SECTOR, 1, 1, 2, 16, 4185, 248, 17)
    data[54:62] = b"FAT16   "
    data[510:512] = b"\x55\xaa"
    chain(data, 0, 0xfff8)
    for i in range(1, 11):
        chain(data, i, 0xffff)
    data[BASE - SECTOR:BASE - SECTOR + 32] = record("image", 2, True)
    data[BASE:BASE + 64] = record("sdx55m", 3, True) + record("modem_pr", 4, True)
    files = (record("sbl1.mbn", 5) + record("apps.mbn", 6) + record("qdsp6sw.mbn", 7) +
             record("xbl_cfg.elf", 8) + long_record("multi_image.mbn", "MULTI_~1.MBN", 9) +
             record("other", 10, True))
    data[BASE + SECTOR:BASE + SECTOR + len(files)] = files
    return data


def inspect(data):
    class OnlyDirectory(io.BytesIO):
        def read(self, count=-1):
            if count < 0 or self.tell() + count > BASE + SECTOR * 2:
                raise AssertionError("unexpected payload or profile read")
            return super().read(count)

    return TEST["inspect"](OnlyDirectory(data), len(data))


class Metadata(unittest.TestCase):
    def test_trimmed_or_whole_without_following_unknown_entries(self):
        data = volume()
        result = inspect(data)
        self.assertTrue(result["fat_free_tail_removed"])
        self.assertEqual(result["oem_ids"], [6, 8, 21, 37, 38])
        self.assertTrue(result["core_file_chains_complete"] and result["modem_pr_directory"])
        self.assertEqual(result["id38_name"], "xbl_cfg.elf")
        self.assertEqual(result["id38_target"], "xbl_config.elf")
        self.assertEqual(result["extracted_files"], 0)
        self.assertFalse(result["authorized_to_start"])
        full = data.ljust(4185 * SECTOR, b"\0")
        self.assertFalse(inspect(full)["fat_free_tail_removed"])

    def test_truncated_live_cluster_fat_mismatch_and_loop_refused(self):
        for data in (volume()[:-1], volume()[:-SECTOR], volume() + b"\0"):
            with self.assertRaises(ValueError):
                inspect(data)
        for pos in (FAT2 + 10, 510, 54, BASE + SECTOR + 4 * 32 + 13):
            data = volume()
            data[pos] ^= 1
            with self.subTest(pos=pos), self.assertRaises(ValueError):
                inspect(data)
        for i, value in ((2, 2), (3, 2), (5, 5), (6, 0xfff7), (6, 0), (7, 8), (8, 0xfff4)):
            data = volume()
            chain(data, i, value)
            with self.subTest(i=i, value=value), self.assertRaises(ValueError):
                inspect(data)

    def test_missing_or_overlapping_files(self):
        data = volume()
        start = BASE + SECTOR
        data[start] = 0xe5
        self.assertFalse(inspect(data)["core_file_chains_complete"])
        for cluster, size in ((5, 1), (6, 0), (6, 1024), (0xffff, 64)):
            data = volume()
            struct.pack_into("<HI", data, start + 32 + 26, cluster, size)
            with self.subTest(cluster=cluster, size=size), self.assertRaises(ValueError):
                inspect(data)
        data = volume()
        other = long_record("xbl_config.elf", "XBL_CO~1.ELF", 10)
        data[start + 7 * 32:start + 7 * 32 + len(other)] = other
        with self.assertRaises(ValueError):
            inspect(data)

    def test_active_layout_does_not_read_payload_or_private_areas(self):
        data = volume()
        # The ignored entries point outside the volume. Traversal would fail.
        folder = BASE + SECTOR + 8 * 32
        for index, entry in enumerate(("efs1.bin", "efs2.bin", "efs3.bin", "mdmddr.mbn")):
            data[folder + 32 * index:folder + 32 * (index + 1)] = record(entry, 0xfff7)
        # The previous blank directory entry must not mask any of them.
        data[folder - 32:folder] = record("other2", 0xfff7, True)
        result = inspect(data)
        self.assertFalse({16, 17, 20, 34} & set(result["oem_ids"] + result["missing_oem_ids"]))
        self.assertEqual(result["cmnlib64_entries"], 0)
        self.assertFalse(result["cmnlib64_reference_lengths"])
        self.assertFalse(result["manufacturer_signature_verified"] or result["board_and_region_verified"])
        self.assertFalse(any(name in str(result) for name in ("efs", "mdmddr", "other")))

    def test_common_library_metadata_only_and_reject_crosslinks(self):
        data = volume()
        data[BASE + 64:BASE + 96] = record("cmnlib64.mdt", 10)
        result = inspect(data)
        self.assertEqual(result["cmnlib64_entries"], 1)
        self.assertFalse(result["cmnlib64_reference_lengths"])
        for cluster in (2, 3, 5, 8, 0xfff7):
            data[BASE + 64:BASE + 96] = record("cmnlib64.mdt", cluster)
            with self.subTest(cluster=cluster), self.assertRaises(ValueError):
                inspect(data)

    def test_never_accept_cli_target_or_mix_actions(self):
        script = ROOT / "scripts/alioth_fat16.py"
        for args in (["--check-active-layout", "/dev/test"],
                     ["--check-active-fpcali", "--check-active-layout"], ["--check-active"]):
            run = subprocess.run([sys.executable, "-IB", str(script), *args], capture_output=True)
            self.assertNotEqual(run.returncode, 0)
            self.assertIn(b"No action", run.stderr)

    def test_exact_oem_mapping_and_reference_chain_lengths(self):
        ids = TEST["FAT"]["X55"]
        self.assertEqual(set(ids), FW["OEM"])
        self.assertFalse(set(ids.values()) & {16, 17, 20, 34})
        if TEST["IMAGE"].is_file():
            result = TEST["check"]()
            self.assertEqual((result["cmnlib64_entries"], result["cmnlib64_reference_lengths"]), (7, True))
            self.assertEqual(result["oem_ids"], sorted(ids.values()))

    def test_pinned_reader_rejects_wrong_hash_and_links(self):
        check = TEST["check"]
        with tempfile.TemporaryDirectory() as temp:
            file = Path(temp) / "fake"
            data = volume()
            file.write_bytes(data)
            link = file.with_name("link")
            link.symlink_to(file)
            for path, sha in ((file, "0" * 64), (link, hashlib.sha256(data).hexdigest())):
                with patch.dict(check.__globals__, {"IMAGE": path, "SHA": sha, "LENGTH": len(data)}), \
                        self.assertRaises(ValueError):
                    check()


class Import(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / "source"
        self.target = self.base / "out"
        self.manifest = self.base / "oem.sha256"

    def fixture(self, names):
        lines = []
        for name in sorted({*FW["CORE"], *names}):
            src = "image/sdx55m/" + name
            lines.append(self.fake(src))
        lines.append(self.fake("image/modem_pr/mock.mbn"))
        self.manifest.write_text("".join(lines))

    def fake(self, src):
        path = self.root / src
        path.parent.mkdir(parents=True, exist_ok=True)
        data = b"anonymous:" + src.encode()
        path.write_bytes(data)
        return hashlib.sha256(data).hexdigest() + "  " + src + "\n"

    def test_legacy_and_factory_name_have_one_destination(self):
        for name in ("xbl_config.elf", "xbl_cfg.elf"):
            self.fixture([name])
            target = self.target.with_name(name + ".tree")
            report = FW["prepare"](self.root, self.manifest, target)
            self.assertEqual(report["oem_images"], 4)
            self.assertNotIn("xbl_config.elf", report["missing_oem_images"])
            result = target / "usr/lib/firmware/qcom/sdx55m"
            self.assertFalse((result / "xbl_cfg.elf").exists())
            self.assertEqual((result / "xbl_config.elf").read_bytes(), (self.root / "image/sdx55m" / name).read_bytes())
            self.assertEqual((result / "xbl_config.elf").stat().st_mode & 0o777, 0o600)

    def test_duplicate_id_manifest_rejected_before_staging(self):
        self.fixture(["xbl_cfg.elf", "xbl_config.elf"])
        with self.assertRaises(ValueError):
            FW["prepare"](self.root, self.manifest, self.target)
        self.assertFalse(self.target.exists())

    def test_alias_requires_exact_path_and_integrity(self):
        for name in ("xbl_cfg.ELF", "xbl_cfg.elf.", "xbl_cfg.bin", "../xbl_cfg.elf",
                     "xbl_cfg.elf/other", "other/xbl_cfg.elf"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                FW["destination"]("image/sdx55m/" + name)
        self.fixture(["xbl_cfg.elf"])
        path = self.root / "image/sdx55m/xbl_cfg.elf"
        path.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            FW["prepare"](self.root, self.manifest, self.target)
        path.unlink()
        path.symlink_to(self.manifest)
        with self.assertRaises((ValueError, OSError)):
            FW["prepare"](self.root, self.manifest, self.target)
        self.assertFalse(self.target.exists())


if __name__ == "__main__":
    unittest.main()
